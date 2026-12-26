# 工作流（JMComic HUD）

这份文档是**做改动的固定流程**，从定位问题到发版验收都按它走。目标是：每一步都能复现、每次改动都能回滚、
每个结论都有测试或日志撑腰。新接手的人（或 AI 助手）先读这一页，再读 `部署说明.md` 里的对应章节。

> **红线（先看）**：任何安装包、压缩包、Release 附件和交付物都不得包含个人信息。打包和发布前必须按
> 第 9 节检查；发现即中止，不得上传。

---

## 0. 三个入口

| 入口 | 用途 |
| --- | --- |
| `启动HUD.cmd` | 双击启动（`hud\start-hud.cmd` → `hud\launch.ps1` → `pythonw hud\app.py`） |
| `.venv\Scripts\python.exe` | **所有 Python 命令都用它**；系统 `python` 没装 curl_cffi，会让 VPN/订阅相关测试假失败 |
| `tests\manual\run_all.py` | 全量手工回归：逐个文件起独立子进程，45 个文件全 PASS 才算过 |

> 不要用 `python -m unittest discover -s tests\manual`：所有文件会挤进同一进程，
> `test_bugfix_route.py` / `test_cover_route.py` / `test_translate_route.py` 会把
> `logging_setup.setup` 打成返回 `None`，导致 `test_logging.py` 报 `'NoneType' object has no attribute 'info'`。

---

## 1. 接到需求先判断类型

- **报障（"X 显示异常 / 用不了"）**：先找证据，再改代码。
  1. 读最新会话日志 `logs\hud-*.log` 和 `logs\tasks\*.log`，找出失败行原文；
  2. 用行号定位代码（`grep` 到函数，`read` 到具体分支），确认"根因"而不是"现象"；
  3. 能复现就写一个最小复现（本地 HTTP 服务、合成数据、桩对象），不能复现就明确说明。
- **新功能（"能不能加…"）**：先给方案（做什么、不做什么、风险），用户点头再动手；
  方案要落到"参数表 / 接口字段 / 界面元素 id"，避免实现完再对不齐。
- **纯界面调整**：先确认是否影响 id 与事件绑定（本项目所有前端交互都绑 id，改结构容易断）。

---

## 2. 改代码的三条硬规则

1. **只做最小改动**：先修根因，再考虑顺手加防御；不要在一次提交里混入无关重构。
2. **同层加防线**：修完一个入口，检查同一条链路上的其它入口会不会踩同样的坑
   （例：修了前台下载的进度，就要确认队列、修复任务、定时任务三个入口都走同一套计算）。
3. **`hud\*.py` 和 `hud\web\*` 用编辑工具逐处替换**，不要整文件覆盖：
   本机沙箱对 `hud\` 的整文件写入/删除偶发 `UnauthorizedAccessException`，逐处 `edit` 才稳。
   同理，`JMComic\logs\`、`tests\manual\` 目录在沙箱里不可写/不可删，属环境限制，不是代码问题。

---

## 3. 测试怎么写

- 纯函数、可离线的逻辑 → `tests\manual\test_*.py`（`unittest`，文件头补
  `ROOT = Path(__file__).resolve().parents[2]` 与 `sys.path.insert`，因为 `run_all.py` 是子进程跑的）。
- 涉及日志/网络的 → 用桩：`_Stub` 对象、`ThreadingHTTPServer` 慢速滴流、`assertLogs`。
- 前端逻辑 → `tests\manual\test_*_ui.js`：`vm.runInContext` 加载 `app.js`，用一个最小 DOM 桩
  （`document.querySelector/querySelectorAll`、`classList`、`localStorage`），断言渲染出的 HTML 片段。
- 测试要断言**行为**，不是断言实现细节；改了行为就同步改断言，并在提交说明里写清为什么。
- 新增测试文件后，`run_all.py` 会自动收录（它扫目录），不用登记。

---

## 4. 每次改动都要跑的回归

```powershell
cd JMComic
.\.venv\Scripts\python.exe tests\manual\run_all.py          # 45 个文件全 PASS
Get-ChildItem tests\manual\*.js | ForEach-Object { node $_.FullName }   # 全部 OK
node --check hud\web\app.js                                  # JS 语法
.\.venv\Scripts\python.exe tests\manual\check_html.py        # id 无重复、section 数、标签闭合
.\.venv\Scripts\python.exe -c "import ast,pathlib; [ast.parse(p.read_text(encoding='utf-8-sig')) for p in pathlib.Path('hud').glob('*.py')]; print('AST OK')"
```

`check_html.py` 会打印 `ids / sections` 计数：结构改动后这个数字会变（例如页签合并后是 227 ids / 5 sections），
变了要顺带确认是预期变化，而不是漏拷了控件。

---

## 5. 版本、文档、发布（一次改动收尾的四件事）

1. **版本号**：`hud\__init__.py` 的 `__version__` 自增（修 bug / 小功能 = 补丁位；成体系的功能 = 次版本位）。
2. **CHANGELOG**：`CHANGELOG.md` 顶部加 `## [x.y.z] - 日期`，分 `Summary / Added / Changed / Fixed / Tests`，
   Tests 里写清新增文件与用例数。
3. **部署说明**：`部署说明.md` 按节号追加（现在是第三十五节之后），写"用户视角怎么用 + 关键实现位置"。
4. **提交与发布**：

```powershell
git add <改动的文件>            # 只加源码/文档，不加 tests/、.hud/、logs/、option.yml
git commit -m "feat(hud): ..."
git -c http.proxy=http://127.0.0.1:7890 push origin master:main   # 本地 master → 远端 main
git tag -a vX.Y.Z -m "HUD X.Y.Z"
git -c http.proxy=http://127.0.0.1:7890 push origin vX.Y.Z
```

- 推送 GitHub 必须走本机代理 `127.0.0.1:7890`；代理没起时
  `Start-Process .\bin\mihomo.exe -ArgumentList "-d",".hud\vpn\runtime","-f",".hud\vpn\runtime\config.yaml" -WindowStyle Hidden`，
  用完 `Get-NetTCPConnection -LocalPort 7890 -State Listen` 取 PID 后 `Stop-Process`。
- 本地已装提交前钩子（`git config core.hooksPath .githooks`），会拦 `option.yml`、`.hud/`、`logs/`、密钥、二进制。
- GitHub PAT 固定从仓库根目录的 `KEY.txt` 读取。**`KEY.txt` 用完不要删除**：留在本机仓库根目录，以后发布继续复用这一份；但**绝对不能上传**——不得提交、推送、打包进安装包/压缩包/Release 附件/截图/诊断包/交付说明。`.gitignore` 已忽略 `/KEY.txt`、`.githooks` 也会拦截；每次暂存和发布前再确认 `git status`、`git diff --cached --name-only` 不含 `KEY.txt`。PAT **不得写入仓库、工作流、命令参数、URL、Git 配置、日志或发行说明**；只在发布进程内存中读取，发布结束清除进程变量。先确认 `origin` 是预期的 GitHub HTTPS 仓库、暂存区没有凭据或用户数据。不要运行会打印凭据的命令，也不要把 PAT 放在 URL、Git 命令参数、配置文件、日志或发行说明里。
- 一次性推送：在同一个 PowerShell 进程中读入 `KEY.txt` 的 PAT，生成 `x-access-token:<PAT>` 的 Basic 认证值，通过子进程环境 `GIT_CONFIG_COUNT` / `GIT_CONFIG_KEY_n` / `GIT_CONFIG_VALUE_n` 给 Git 设置仅限 `https://github.com/` 的 `http.https://github.com/.extraHeader`。同时禁用 credential helper、交互提示和 HTTP 重定向。用上述代理推送 `master:main` 和显式版本标签，不使用 `--force`；检查两次的退出码。API 发版用内存中的 Bearer 头，不打印请求头。用后在 `finally` 清除进程变量，**保留 `KEY.txt` 不删**；一旦发现 `KEY.txt` 内容出现在提交/产物/日志，按第 9 节立即处置并轮换 PAT。
- GitHub API 用仓库数字 id `1476501417`（路径里带尾点 `J.E.T.S.` 会 404）；建 Release 时
  `make_latest` 必须是字符串 `'true'`，且中文 body 要 `[System.Text.Encoding]::UTF8.GetBytes($json)`。

> 发布前必做：按第 9 节检查所有要上传/交付的产物（安装包、压缩包、Release 附件、截图、诊断包）。
> 含个人信息一律不得发布，也不得用“先传再删”的方式绕过。

---

## 6. 界面改动的额外检查

- 所有控件都靠 `id` 绑定事件；改结构时**保留原 id**，只调整层级与顺序。
- 页签合并这类结构调整，保留旧名字的别名（`TAB_ALIAS`），避免旧书签/脚本白屏。
- 改完用运行中的 HUD 自检：`Invoke-WebRequest http://127.0.0.1:<端口>/app.js` 看是否已在提供新文件
  （静态资源是 `no-cache`，刷新即可，不用重启进程；版本号要重启才变）。
- 新增 UI 文案统一中文、短句；`.cmd` 文件里不要写中文（GBK/UTF-8 在 cmd 下都会乱码报错）。

---

## 7. 交付说明的写法

固定四段：**改了什么（用户视角）→ 关键实现（文件 + 行号/函数名）→ 验证结果（跑了什么、多少项过）
→ 需要用户做什么（刷新 / 重启 / 装依赖）**。没验证的部分要明说（例如"没有真机像素级截图复核"），
不要用"应该没问题"糊过去。

---

## 8. 常见坑速查

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 测试大量 `缺少 curl_cffi 依赖` | 用了系统 `python` | 换 `.venv\Scripts\python.exe` |
| `test_logging` 报 `NoneType.info` | 用 discover 把测试挤进同一进程 | 用 `run_all.py` |
| 提交后 `src/jmcomic` 一堆假 M | 覆盖后 mtime 变了 | `git add -A -- src/jmcomic` 归零 |
| `python "$env:TEMP\x.py"` 报文件不存在 | 沙箱把 `$env:TEMP` 指到临时目录 | 写绝对路径 `C:\Users\...\Temp\x.py` |
| GitHub API `Problems parsing JSON` | 中文没按 UTF-8 编码 | `UTF8.GetBytes` + `charset=utf-8` |
| 写 `hud\*.py` 被拒 | 沙箱 ACL | 用 `edit` 逐处改 |

---

## 9. 发布产物 / 安装包：绝不包含个人信息

这条是红线，优先级高于打包方便、交付速度和“顺便把本机配置带上”。任何会交给用户或上传到 GitHub 的文件
——安装程序 `.exe`、zip/7z、Release 附件、示例包、截图、调试/诊断日志——都不得包含个人信息：

- 真实配置：`option.yml` / `option.yaml` / `.env*` / `*.local.yml` / `*.local.yaml` / `*.secret.*`
  （账号、口令、cookies、代理凭据、CA 路径等）；
- `.hud/`（登录态、VPN 订阅与运行配置、WebView cookies/缓存、鉴权文件等）；
- `downloads/`（本地下载库）、`videos/`（本地视频）、`memory/`（记忆库）、`logs/`（会话/任务日志）；
- `KEY.txt`、GitHub token、私钥/证书容器、订阅地址、明文口令（`KEY.txt` 是本机发布凭据，按第 5 节保留在本机复用，绝不进入提交、安装包、压缩包、Release 附件或任何交付物）；
- 由以上内容派生或粘贴出来的内容（打包进 zip/安装包、上传的截图、诊断报告、提交信息等）。

允许进入安装包的只有：应用源码/文档、`models/`、`bin/` 等无个人数据的运行时、第三方依赖，
以及只有占位符的 `option.example.yml`。模板里不得出现真实账号、口令或订阅地址。

### 9.1 安装包构建硬规则

1. **白名单组装**：只能按明确清单把源码、运行时和依赖复制进 staging，不得直接打包整个项目目录，
   也不得靠“打包后再删”补救。
2. **构建前必须检查 staging**：发现以下任一项立即中止，不能生成安装包：
   - 顶层出现 `option.yml` / `option.yaml`、`.hud/`、`downloads/`、`logs/`、`memory/`、`tests/`、
     `.git/`、`KEY.txt`、`.env*`、`*.local.yml`、`*.secret.*`；
   - 源码/工具目录中夹带真实配置、`KEY.txt`、私钥/证书容器等敏感文件名；
   - 文本内容命中 GitHub token、私钥块等高置信度凭据特征。
   本机构建器为工作区 `_tools\installer\build_installer.ps1`；可用 `-CheckOnly` 只组装并检查 staging，
   检查通过后再编译安装包。构建脚本和模板修改后必须保留这些检查。
3. **默认配置来源唯一**：安装包只能从 `option.example.yml` 复制生成 `option.yml`，且仅在目标位置
   不存在时才写入；绝不覆盖用户已有配置，绝不把构建机上的真实配置带进去。
4. **不回写用户数据**：安装/卸载过程不得把用户数据回写到安装包、构建目录或源码库；卸载默认保留
   `option.yml`、`.hud/`、`downloads/`、`logs/`、`memory/`。
5. **个人信息迁移必须由用户显式完成**：如果以后提供“从旧机器迁移”，只能由用户在目标机安装完成后
   手动选择/导入；不得在安装器里提供“自动把本机配置、订阅或下载库打进安装包”的入口或默认行为。
6. **交付说明写明**：交付/发布说明中明确写“安装包/Release 附件未包含个人信息”；不要把“应该没带”
   当验证结论。
7. **泄露处置**：一旦发现产物含个人信息，立即停止上传；已经上传的删除附件/Release；轮换已暴露的
   口令、token、订阅地址；检查同一批次的其它产物，并告知用户。

> `.githooks/pre-commit` 拦的是“进 Git 的内容”；本节的检查拦的是“发布/交付的内容”，两者都要过。
