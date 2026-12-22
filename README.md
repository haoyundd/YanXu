# 研序 Agent

研序把一组研究材料整理成带有原文依据的 Word 报告。读到一个数字或结论时，你可以点回原文，查看审阅者的判断，再沿证据图找到受它影响的段落。

**[下载 Windows x64 版](https://github.com/haoyundd/YanXu/releases/download/v2.1.0/YanXu-2.1.0-Windows-x64.zip)** · [版本说明与校验文件](https://github.com/haoyundd/YanXu/releases/tag/v2.1.0) · [首次使用](#首次使用) · [从源码运行](#从源码运行) · [Docker 部署](#docker-部署)

![研序证据图。以正文中的等待时间为中心，左侧展示材料、原文和研究发现，右侧展示报告段落与审阅记录。](docs/images/evidence-graph.png)

图中的记录只写了「采用室内测量，等待时间为 3 秒」。它能支持实验条件，却不足以证明「等待 3 秒最优」。研序把原文、正文主张和审阅意见放在同一条证据链上，方便你判断这句话能写到什么程度。

<details>
<summary>查看研究概览、用量和研序助手</summary>

![研究概览，包括已引用材料、段落正审、章节反审、全局审阅、Word 下载和研序助手。](docs/images/workspace.png)

</details>

两张截图均来自合成材料和脚本模型的浏览器测试。图中的用量和耗时仅用于演示界面。

## 首次使用

Windows 版在本机启动服务，用浏览器打开工作台，无需另装 Python、Node.js 或 Docker。本版在 Windows 11 x64 上验证，程序尚未做代码签名。

<details>
<summary>下载后如何检查文件完整性</summary>

在下载目录打开 PowerShell，运行以下命令，将输出的摘要与同一版本的 [SHA256SUMS.txt](https://github.com/haoyundd/YanXu/releases/download/v2.1.0/SHA256SUMS.txt) 逐位对照。若不一致，请勿运行。

```powershell
Get-FileHash .\YanXu-2.1.0-Windows-x64.zip -Algorithm SHA256 | Select-Object -ExpandProperty Hash
```

</details>

1. 下载上方的 `YanXu-2.1.0-Windows-x64.zip`，**完整解压**到独立文件夹，保留 `_internal`。GitHub 自动生成的 `Source code` 是源码包。
2. 双击 `start.bat`，保留启动窗口。浏览器会打开 [本机工作台](http://127.0.0.1:8766/)。如果没有自动打开，可手动访问该地址。
3. 从启动窗口复制**本机设置码**，在首次设置页创建管理员和个人研究账号。两者的账号名和密码都要不同，密码长度为 15 至 256 个字符。分别离线保存两份一次性恢复码。
4. 用**个人研究账号**登录，选择「新建研究」。可以先上传材料，在「材料」页检查解析结果和原文位置。
5. 开始需要模型的研究前，在解压目录打开 PowerShell，执行下面的命令，按提示输入自己的 DeepSeek API Key。输入时不会显示密钥。

```powershell
.\ResearchConsole.exe --configure-key
```

| 容易混淆的凭据 | 什么时候用 |
| --- | --- |
| 本机设置码 | 仅用于首次初始化，15 分钟内有效，一次性使用。过期可双击 `setup-code.bat` 重新生成。 |
| 账号密码与恢复码 | 日常用密码登录，忘记密码时使用该账号的恢复码。新恢复码请单独保存。 |
| DeepSeek API Key | 由工作台维护者配置，供研究和助手调用模型。Windows 使用当前系统用户的 DPAPI 保存。未保存本机密钥时，也可使用启动进程的 `DEEPSEEK_API_KEY` 环境变量。 |

**数据与费用**　发布包不含预设账号、模型密钥、平台余额或研究数据。材料在工作台所在机器上解析。调用模型时，研究要求、相关材料片段和稿件等上下文会发送给 DeepSeek，可能产生费用。请先确认材料允许外发。

<details>
<summary>从旧版升级、迁移数据或更换端口</summary>

- Windows 默认数据目录为 `%LOCALAPPDATA%\ResearchConsoleV5`。如果设过 `RESEARCH_APP_V5_DATA`，请以该变量指定的目录为准。Windows 和服务器各自保存数据，不会自动同步。
- 升级前先停止旧进程，备份完整数据目录和另行保存的历史档案，再将新版解压到新文件夹。首次启用账号时，可识别的旧研究会归入首次创建的个人研究账号。已有账号的工作台直接登录。
- 若默认端口被占用，可在 PowerShell 执行 `.\ResearchConsole.exe --port 8770 --no-browser`，然后访问 `http://127.0.0.1:8770/`。同一数据目录请只运行一个实例。
- 在解压目录运行 `.\ResearchConsole.exe --research-preflight` 可检查解析模块、数据契约和 Word 渲染脚本是否齐全。实际版面渲染还需要可用的 Word 或 LibreOffice 环境。

</details>

## 完成一次研究

| 步骤 | 在工作台上做什么 | 研序如何处理 |
| --- | --- | --- |
| 1 · 整理材料 | 填写主题、研究要求、目标字数和单项预算，上传 DOCX、PDF、XLSX | 保存原件，提取段落、页内文本和表格，分配可回查的来源与位置。 |
| 2 · 开始研究 | 在「运行」页跟踪计划、工具调用和已登记的发现 | 主 Agent 拆解问题，按需委派专家，检索和阅读证据，再按章节组织正文。 |
| 3 · 核对证据 | 从「报告」打开引文或在「证据图」选中主张 | 展示证据、研究发现、正文与审阅的关系。可搜索、缩放和逐层展开。 |
| 4 · 查看审阅 | 打开「审计」，核查问题与修订影响 | 独立审阅逐段检查支持关系，按章回查重要遗漏，并做全篇核对。程序校验数字、单位与引用位置，按依赖关系安排复审。 |
| 5 · 交付与复核 | 查看版本、下载 Word，按需逐页验收 | 内容检查与 Word 回读通过后标记为「报告已交付」。版面验收单独记录。仍有重要问题且已有正文时，可查看审阅稿和剩余问题。 |

每项研究支持 1 至 30 份文件，单个文件上限 60 MiB，总计上限 80 MiB。扫描件和复杂表格请先核对提取内容。自动审阅不能代替研究者对原始资料和结论的最终判断。

**账号和预算**　管理员开通账号、查看用量和追加累计额度，管理界面不提供其他用户的研究内容。研究者自行设置单项预算，研究任务和助手的模型调用共用个人额度。追加额度后由本人手动继续任务。退出网页后，运行中的研究可在服务进程存活期间继续执行。

## 实现方式

科研能力随应用一起分发，无需安装外部 Skill。模型负责选取依据、组织论证和判断支持关系，程序负责原文坐标、版本、提交去重和文件校验。

| 模块 | 职责 |
| --- | --- |
| [研究编排](app/backend/agent/research.py) | Deep Agents 构建主 Agent、专家和独立审阅上下文。LangGraph 根据已登记成果选择规划、写作、审阅、修复或交付节点。 |
| [科研服务](app/backend/research/service.py) | 解析材料、登记研究发现与正文、核验证据、导出并回读 Word。 |
| [证据图](app/backend/research/evidence_graph.py) | 关联来源、引用、主张和审阅，计算变更影响与可复用结果。 |
| [执行队列](app/backend/agent/worker.py) | SQLite 持久化任务，配合图检查点恢复执行。 |
| [账号](app/backend/accounts.py) 与 [额度](app/backend/quota.py) | 校验身份、任务归属和个人可用额度。 |
| [Web 工作台](app/frontend/src) | React、TypeScript 与 FastAPI 通过 HTTP 和 SSE 提供报告阅读、原文定位与执行进度。 |

## 从源码运行

以下命令在仓库根目录的 PowerShell 中执行。构建环境为 Python 3.12 和 Node.js 24。后端依赖见 [锁定清单](app/requirements-lock.txt)，包含 Deep Agents 0.7.46 和 LangGraph 1.2.25。

```powershell
git clone https://github.com/haoyundd/YanXu.git
cd YanXu
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r app\requirements-lock.txt
npm --prefix app/frontend ci
npm --prefix app/frontend run build
.\.venv\Scripts\python.exe -X utf8 app\launcher.py
```

源码启动也使用上面的首次设置流程。将启动命令换成 `.\.venv\Scripts\python.exe -X utf8 app\launcher.py --configure-key` 可单独配置本机密钥。

<details>
<summary>运行离线测试和构建 Windows 包</summary>

在安装依赖并构建前端后执行。离线回归使用合成材料和测试模型，不消耗 DeepSeek 额度。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -p "test_*.py"
node --test tests/test_v2_briefing.mjs tests/test_v2_graph.mjs tests/test_v2_reading.mjs
```

[浏览器回归](tests/account_browser.py) 另需 Playwright 和可用的 Chromium 浏览器。它覆盖桌面与窄屏登录、任务进度、账号隔离和 Word 下载回读。

```powershell
.\.venv\Scripts\python.exe -m pip install pyinstaller==6.22.3
.\.venv\Scripts\python.exe -X utf8 app\build.py
```

构建结果位于 `app\release\ResearchConsole\` 和 `app\release\研序Agent-Windows.zip`。GitHub 发布时将压缩包改为带版本号的英文文件名。

</details>

## Docker 部署

[服务器入口](app/server.py) 要求挂载已初始化的账号库。先在本机完成首次设置，再将数据迁移至 Linux 服务器。仓库提供 [Dockerfile](deploy/Dockerfile)、[Compose 配置](deploy/compose.yaml) 和 [Nginx 子路径示例](deploy/yanxu.location.conf)。

<details>
<summary>将本机工作台迁移到 HTTPS 站点下的 /yanxu/</summary>

**第一步，生成私有迁移包。** 等待研究和助手回复结束，确认用量已结算，关闭本机工作台。以下命令使用默认数据目录和未被占用的输出文件名。

```powershell
.\.venv\Scripts\python.exe -m deploy.snapshot "$env:LOCALAPPDATA\ResearchConsoleV5" "$HOME\yanxu-private.tar.gz"
```

迁移包包含账号库、原始材料、任务和助手记录，不含平台密钥和旧登录会话。请通过加密通道传输，核对脚本输出的 SHA-256，切勿将它提交到 Git 或上传至 Release。

**第二步，在 Linux x86-64 服务器上构建并校验。** 在仓库根目录执行以下命令。仅在全新的部署目录解包，已有数据时请先单独备份并选择空目录。假设迁移包保存在当前用户的家目录。

```bash
docker build -f deploy/Dockerfile -t yanxu:2.1.0-server.1 .
test ! -e deploy/data && test ! -e deploy/manifest.json || exit 1
sudo tar --numeric-owner -xzpf "$HOME/yanxu-private.tar.gz" -C deploy
sudo install -d -m 700 -o 10001 -g 10001 deploy/secrets
docker run --rm -i --network none \
  -v "$PWD/deploy/data:/data:ro" \
  -v "$PWD/deploy/manifest.json:/manifest.json:ro" \
  yanxu:2.1.0-server.1 python - /manifest.json < deploy/verify_snapshot.py
```

**第三步，接入 HTTPS 并启动。** 校验通过后，将 API Key 经安全方式写入服务器的 `deploy/secrets/deepseek`，让容器用户 `10001:10001` 可读，文件权限设为 `0600`。将下方域名换成实际站点，`YANXU_ORIGIN` 只填写站点来源，不含路径。

```bash
YANXU_ORIGIN=https://research.example.org docker compose -f deploy/compose.yaml up -d
docker compose -f deploy/compose.yaml ps
```

将 Nginx 示例复制到对应 HTTPS 站点的 `server` 块中，替换全部 `COOKIEID`。默认容器数据目录 `/data` 对应 `bd47413b5c03`，取自该路径字符串的 SHA-256 前 12 位。检查代理配置后重载，访问 `https://research.example.org/yanxu/`。容器端口仅映射到宿主机 `127.0.0.1:8768`。

建议使用单独的受信任站点。共享域名下的不同路径仍属于同一浏览器来源。上线前请核对账号归属、材料下载、事件流与备份恢复。

</details>
