# J.E.T.S — JMComic HUD

一个给 [JMComic-Crawler-Python](https://github.com/hect0x7/JMComic-Crawler-Python) 套上「桌面控制台」的衍生项目：无边框小窗 + 本地 Web 界面（pywebview / WebView2），把下载、搜索、定时、VPN 这些平时要改配置、敲命令的活，变成点几下按钮。

> 本项目基于 **JMComic-Crawler-Python**（作者 [hect0x7](https://github.com/hect0x7)，MIT）修改而来，下载内核与 `option.yml` 体系都来自上游。
> 不跟随上游更新、也不向上游提交改动；来源与许可见 [CREDITS.md](./CREDITS.md) 与 [LICENSE](./LICENSE)。
> 仅限个人学习与技术研究，请遵守当地法律与站点条款，不要公开分享订阅链接或账号。

- 当前版本：**2.8.0**（版本变化见 [CHANGELOG.md](./CHANGELOG.md)）
- 平台：Windows 10 / 11（依赖 WebView2 运行时与 Python 3.11）
- 详细部署与排查：[部署说明.md](./部署说明.md)
- 改代码的流程与验收标准：[WORKFLOW.md](./WORKFLOW.md)（给维护者与 AI 助手看的固定流程）

---

## 功能一览

界面分 6 个页签（2.0.4 起「定时」并入「下载」、「VPN」并入「代理」；2.8.0 起视频栏并入「下载」）：

| 页签 | 能做什么 |
| --- | --- |
| **搜索** | 站内搜索、周榜/月榜、详情弹窗；顶部可切换「JM 漫画 / H 站视频」范围，H 站结果支持播放、加入视频下载、复制公开链接；已入库的本子整条卡片绿色边框 + 「已入库」徽章，按钮变「重新下载」 |
| **推荐** | 按你的收藏与浏览记录推荐本子；「换一批」会真正换到新的一批 |
| **库** | 浏览本地下载目录、分类/排序、TAG 搜索、封面预览；**一键修复缺页**（按车号比对官网页数，缺页自动排队）；每本可看详情，作者与 TAG 一点即搜 |
| **下载** | 任务队列与实时进度（章节 / 图片粒度、失败张数）；多选时每 5 本自动平均拆成多个任务（12 → 4/4/4）；「H 站视频」分区解析公开影片链接、加入视频下载队列与同源播放；下方「定时任务」分区含五档节奏（大运 / 轿车 / 飞机 / 火箭 / 闪电）、VPN 路由联动降档、每日流量预算、风控自动降档 |
| **代理** | 当前网络（JMComic 代理接管、系统代理检测）＋ 下方「VPN（mihomo）」分区：内核安装与守护、订阅导入（Cloudflare 指纹协商）、节点测速/记忆/一键选最快、规则匹配与网络诊断、TUN 模式、崩溃自愈与开机自启 |
| **设置** | 账号、搜索与缓存、网络与下载、本地库与系统，分模块呈现 |

其它细节：

- **下载进度**按「章节 + 图片」两级统计，失败图片单独计数，不会把「失败 7 张」写成「失败 1 本」。
- **一键修复缺页**：按车号并发查官网页数，和本地图片数比对，把缺页的本子按缺口从大到小排进修复队列；可随时停止；记忆库里已记页数且本地够的本子不联网。
- **网络诊断**：同时取直连出口 IP 与代理出口 IP，两者相同就说明「流量其实没走代理」。
- **订阅导入**：面板返回 Base64 节点列表时自动换 UA / 追加 `?flag=clash` 重试；也支持直接粘贴 YAML 或 Base64 文本。
- **退出恢复**：退出 HUD 时如果 VPN 内核还在跑，下次启动 2 秒后自动恢复（主动点「停止」不会触发）。

---

## 快速开始

### 1. 准备环境

- Windows 10/11（建议 64 位）
- [WebView2 运行时](https://developer.microsoft.com/microsoft-edge/webview2/)（Win11 一般自带）
- Python **3.11**（项目自带 `.venv` 时可直接用）

### 2. 安装依赖

```powershell
cd JMComic
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m pip install pywebview
```

`pyproject.toml` 里的基础依赖是 `curl-cffi`、`pillow`、`pycryptodome`、`pyyaml`；HUD 额外需要 `pywebview`。

### 3. 配置 `option.yml`

把 `option.example.yml` 复制为 `option.yml`，至少填好账号与下载目录：

```powershell
copy option.example.yml option.yml
```

> 没有 `option.yml` 时 HUD 会拒绝启动（它在项目根目录找这个文件）。

### 4. 启动

双击 **`启动HUD.cmd`**（或 `hud\start-hud.cmd`）。

- 首次启动会请求管理员权限：TUN 模式、系统代理、VPN 内核都需要它；
- 会在本地随机端口起一个 HTTP 服务（只监听 `127.0.0.1`），然后用 WebView2 打开；
- 日志按会话写到 `logs\hud-<时间>-<pid>.log`，任务日志在 `logs\tasks\`。

---

## 目录结构

```text
JMComic/
├─ 启动HUD.cmd            # 双击入口（调用 hud\start-hud.cmd）
├─ option.yml             # 你的配置（不入库）
├─ option.example.yml     # 配置示例
├─ src/jmcomic/           # 上游下载内核（MIT）
├─ hud/                   # 本项目新增的控制台
│  ├─ app.py              # 启动器：HudApp + 本地 Server + WebView2 窗口
│  ├─ core.py             # 业务层：任务队列、搜索、库、设置、SSE 事件
│  ├─ server.py           # 本地 HTTP / SSE 路由
│  ├─ vpn.py              # mihomo 内核、订阅、规则匹配、诊断
│  ├─ schedule.py         # 五档节奏、流量预算、风控降档
│  ├─ repair.py           # 缺页修复、车号解析
│  └─ web/                # 前端（原生 JS，无构建步骤）
├─ tests/manual/          # HUD 的离线用例（run_all.py 逐文件跑）
├─ .hud/                  # 运行状态（VPN 配置、内核、WebView 数据，不入库）
├─ bin/                   # mihomo.exe / wintun.dll（按需下载）
├─ logs/  downloads/      # 日志与下载（不入库）
├─ 部署说明.md            # 完整文档
└─ CHANGELOG.md
```

---

## VPN 模块要点

1. **安装内核**：VPN 页点「安装/更新内核」，从 GitHub Releases 下载 mihomo（自动走镜像与断点续传）。
2. **导入订阅**：粘贴面板订阅链接。HUD 会用浏览器指纹请求；遇到 Cloudflare 人机验证会换指纹重试，遇到 Base64 节点列表会自动改 `?flag=clash` 再取一遍。也可以在面板里点「粘贴订阅内容」，把 YAML/Base64 直接贴进来。
3. **启动**：点「启动」后内核监听 `127.0.0.1:7890`（混合端口），系统代理可单独开关。
4. **TUN 模式**：需要管理员权限；缺 `wintun.dll` 时面板会提供「下载 wintun.dll」，也可以手动放到 `bin\wintun.dll`。
5. **诊断**：点「诊断」会检查内核、控制台 API、系统代理、订阅、当前节点、直连/代理出口 IP，并生成一份可复制的报告。
6. **节点**：支持测速、按延迟排序、搜索、记住上次选择；「测速并选最快」会自动切到延迟最低的节点。

> 订阅与节点属于个人敏感信息，本项目不会上传任何数据；`.hud/`、`option.yml`、`logs/` 都已在 `.gitignore` 中。

---

## 定时任务的五档节奏

定时任务会按「档位」控制并发与间隔，并自动跟随 VPN 规则：

| 档位 | 图片/章节并发 | 章节间隔 | 长停顿 | 每日本数（软额度） | 每日批次（硬上限） |
| --- | --- | --- | --- | --- | --- |
| 🚚 大运 | 1 / 1 | 90–180s | 300–600s 每 2 本 | 10 | 2 |
| 🚗 轿车（默认） | 2 / 1 | 60–120s | 240–420s 每 3 本 | 20 | 3 |
| ✈️ 飞机 | 3 / 2 | 40–80s | 180–300s 每 4 本 | 30 | 5 |
| 🚀 火箭 | 4 / 3 | 20–40s | 120–180s 每 5 本 | 50 | 8 |
| ⚡ 闪电 | 6 / 4 | 10–20s | 无 | 100 | 12 |

- **走代理自动降 1.5 档**，路由未知降 1 档；命中 403/429/风控特征再降 1 档，成功后每批缓慢回升 0.5 档。
- 订阅规则把禁漫域名判成 `REJECT` 时，本批直接不跑。
- 每日本数是**软额度**：超了不硬停，而是再降 0.5 档、本批只下 1 本；**每日批次才是硬上限**。
- 还有每日流量预算（默认 50 GB，0 = 不限），按图片实际字节累计，超了当场停止本批。
- 闪电档会显著提高被机场风控的概率，启用前需要勾选风险确认——这只是警告，不构成责任豁免。

---

## 下载任务与一键修复

- 一次可提交最多 **200** 个车号/图片 ID；超过单任务上限 5 个时，按**平均**拆成多个任务（12 → 4/4/4，而不是 5/5/2）。
- 「一键修复缺页」在**本地库页**（筛选条下方）：扫描本地库 → 每本查官网页数 → 比对本地图片数 → 缺口从大到小自动排队修复；扫描可随时「停止比对」。
- 修复同样遵守 5 个/任务的均分规则，且失败不会影响其它任务。

---

## H 站搜索与视频播放（2.8.0）

- 搜索页顶部切到「H 站视频」后，输入关键词即可搜索 hanime1.me 的公开影片页面；结果支持「播放 / 下载 / 复制链接」。
- 「下载」会解析公开页面提供的视频源并加入下载页的视频队列（串行、关闭 HUD 不续传，文件在 `videos/`）。
- 「播放」走本地同源短期令牌流：页面里的 `<video>` 只加载 `/api/video/stream?token=...`，不直接接触外部媒体地址；
  令牌过期或源失效时点播放器里的「重试」重新解析。
- 只解析公开页面直接给出的视频源；遇到登录、付费、DRM、验证码或访问挑战会直接报错，**不做任何绕过**。
  不处理 HLS，能否播放取决于来源当前是否公开提供可直接访问的视频源。
- 仅限个人学习与技术研究，请只下载/播放你有权访问的内容，并遵守当地法律与站点条款。

---

## 测试

HUD 的用例都是离线的，用项目解释器逐个文件跑（避免相互 monkeypatch 干扰）：

```powershell
.\.venv\Scripts\python.exe tests\manual\run_all.py
```

前端用例（需要 Node）：

```powershell
node tests\manual\test_memory_swr_ui.js
node tests\manual\test_queue_ui.js
# …… tests\manual\test_*_ui.js
```

---

## 常见问题

**顶栏显示「系统代理」但下载很慢？**
说明 JMComic 自己没有接管代理，请求还在直连。到「代理」页点「接管 JMComic」，顶栏会变成「代理」。

**顶栏显示「代理未连通」？**
`option.yml` 里写的代理端口没有在监听。启动 VPN，或把代理改成实际在用的地址。

**订阅导入失败，提示 Cloudflare 验证？**
先用浏览器打开一次面板完成人机验证；还不行就在停用 VPN 的情况下重试，或者用面板的「一键导入 → Clash」把配置保存成 `.yaml`，在 HUD 里填本机文件路径。

**TUN 模式开不起来？**
需要管理员权限 + `bin\wintun.dll`。在 VPN 页点「下载 wintun.dll」，或用管理员身份重新启动 HUD。

**下载进度一直不动？**
看 `logs\tasks\` 下对应任务的日志；图片级别的「下载完成 / 已存在」都会记在里面。

---

## 致谢与许可

- 上游：[JMComic-Crawler-Python](https://github.com/hect0x7/JMComic-Crawler-Python)，MIT，© 2023 hect0x7
- 内核：[mihomo](https://github.com/MetaCubeX/mihomo)（GPL-3.0），由 HUD 在用户本机按需下载，不随仓库分发
- TLS 指纹：[curl_cffi](https://github.com/lexiforest/curl_cffi)（MIT）
- TUN 驱动：[wintun](https://www.wintun.net/)（GPL-2.0），按需下载，不随仓库分发

本仓库代码同样以 MIT 许可提供，完整署名见 [CREDITS.md](./CREDITS.md)。
