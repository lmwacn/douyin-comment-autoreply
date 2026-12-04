# 抖音作品自动回复

给自己的一条或多条抖音作品开启自动回复。选定作品后，程序每轮依次读完所选作品的评论后等待 20 秒，把新出现的一级文本评论交给 Codex 或 OpenAI 兼容 API 生成回复，再通过抖音 CLI 提交。首次开启时只记录已有评论。

## 安装

需要 Python 3.9+ 和 Git。Python 代码只使用标准库。

```bash
git clone https://github.com/lmwacn/douyin-comment-autoreply.git
cd douyin-comment-autoreply
python3 --version
```

在 macOS 或 Linux 的终端里启动本工具时，如果缺少抖音 CLI，会询问是否从官方下载安装。输入 `y` 后，工具把 CLI 安装到 `~/.local/bin`，并启动扫码登录。官方安装器附带的说明文件保存在本工具的用户数据目录中。

也可以按 [抖音开放平台安装指南](https://lf-aihub.douyinpic.com/obj/developer/douyin-open-cli/douyin-open-cli-installation-guide.md) 手动安装。已安装但未登录时，运行以下命令，用抖音 App 扫码。

```bash
douyin-open-cli auth login
douyin-open-cli auth status
```

## 选择回复后端

### Codex

需要 macOS，以及已安装并登录的 [Codex CLI](https://learn.chatgpt.com/docs/codex/cli)。默认使用 `gpt-6-luna`，可用 `--model` 指定账号有权使用的模型。

```bash
codex login status
python3 watch_comments.py
# 使用其他模型
python3 watch_comments.py --model gpt-6.1-terra
```

### 小米 MiMo

先在本机终端配置 `MIMO_API_KEY`，再运行以下命令。API 模式使用 Python 直接请求模型，可独立于 Codex CLI 运行。

```bash
OPENAI_BASE_URL=https://api.xiaomimimo.com/v1 \
OPENAI_API_KEY="$MIMO_API_KEY" \
python3 watch_comments.py --backend api --model mimo-v2.6-flash
```

### OpenAI 或其他兼容服务

在终端环境设置 `OPENAI_API_KEY` 和 `OPENAI_BASE_URL`。基础地址保留服务商要求的路径前缀（如 `/v1`）。官方 OpenAI API 可省略基础地址。模型名使用服务商提供的 ID。

```bash
python3 watch_comments.py --backend api --model your-model-id
# 服务商使用 Responses API 时
python3 watch_comments.py --backend api --api-protocol responses --model your-model-id
```

API 模式默认调用 `/chat/completions`，选择 `responses` 时调用 `/responses`。地址使用 HTTPS，本机回环服务也可用 HTTP。匿名服务可省略密钥。密钥请留在本机环境变量里。

## 启动、停止和切换作品

1. 运行对应后端的命令，核对终端显示的抖音账号。
2. 输入一个或多个作品序号，例如 `1,3,5`。跨页选择时，先输入 `n` 翻页，再一起输入序号，例如 `2,11`。核对所选作品清单后，输入 `y` 开启公开自动回复。
3. 保持程序运行。新评论有合适的回复时，工具会自动提交，并在终端显示结果。
4. 按 `Ctrl+C` 停止。要换作品，重新运行命令并重新选择作品。

首次开启每条作品时，已有评论只计入基线。再次选择同一作品会继续使用原来的记录，也会处理停机期间出现的评论。SQLite 默认保存在 `~/.local/state/douyin-comment-watch/state.sqlite3`，可以用 `--db 路径` 指定。重启时复用同一份数据库，避免重复回复。提交结果不明确时，工具会查询回复列表核对，并保留未确认记录。

## 查询 Token 用量

运行 `python3 watch_comments.py usage` 查看当前状态库内所有账号和作品的累计用量。使用自定义数据库时，运行 `python3 watch_comments.py usage --db 路径`。查询无需登录或模型密钥。

默认按后端和模型分组。要比较各作品或查看某条作品的模型明细，可运行以下命令。作品 ID 来自选片菜单标题后的方括号。

```bash
python3 watch_comments.py usage --by-video
python3 watch_comments.py usage --video-id 123456789
```

升级后重启监听，新产生的用量会关联到对应作品。此前的记录仍计入总量，在按作品汇总时列为“未归属作品（旧记录）”。

API 读取响应中的 `usage`，Codex CLI 读取本工具启动的单轮任务的 `turn.completed.usage`。总量优先采用上报值，也可由输入和输出相加得到。缓存输入包含在输入中。每次生成单独记录，包括跳过、失败及后续重试。缺失字段显示为 `—`，各列只合计已知值。记录从升级后开始。

## 让 AI 帮你安装

把本仓库链接和下面这段话交给能运行本机终端命令的 AI。扫码和开启公开自动回复由你在本机确认。

> 请按仓库 README 安装这个工具并检查依赖，启动到作品选择菜单。我来扫码、选片并确认开启。模型密钥已配置在本机环境里，请直接引用环境变量。

## 权限与数据

- 模型只收到评论正文，返回回复文本或跳过信号。抖音账号、作品和评论 ID 由主程序处理。
- Codex 在 macOS 沙箱中生成正文，命令、脚本、扩展工具和对用户文件的写入受限。API 后端发出文本请求，没有配置可调用的本地工具。程序会拦截模型返回的工具调用。
- 评论正文会发送给所选模型服务。待处理评论、生成的回复和发送记录可能保存在本机 SQLite 中。
- 抖音评论读写权限由开放平台和账号授权决定。终端显示“已自动提交”表示服务端接受请求，实际可见状态以抖音为准。

## 常见问题

- 找不到 `douyin-open-cli` 或 `codex`：检查对应 CLI 是否已安装并加入 `PATH`，然后在当前终端运行其版本命令。
- 抖音登录失效：停止程序，重新执行 `douyin-open-cli auth login`，再启动。
- API 报认证、模型或接口错误：核对密钥、基础地址、模型名称和 `--api-protocol`。
- 选片后已有评论没有触发回复：第一次扫描用于记录基线，使用之后发出的新评论验证流程。

## 测试与许可

```bash
python3 -m unittest discover -s tests
```

本项目使用 [MIT 许可证](LICENSE)。
