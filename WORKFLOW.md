# 工作流（JMComic HUD）

这份文档是**做改动的固定流程**，从定位问题到发版验收都按它走。目标是：每一步都能复现、每次改动都能回滚、
每个结论都有测试或日志撑腰。新接手的人（或 AI 助手）先读这一页，再读 `部署说明.md` 里的对应章节。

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
- token 不用再问用户：`"protocol=https`nhost=github.com`n`n" | git credential fill` 里有 PAT。
- GitHub API 用仓库数字 id `1476501417`（路径里带尾点 `J.E.T.S.` 会 404）；建 Release 时
  `make_latest` 必须是字符串 `'true'`，且中文 body 要 `[System.Text.Encoding]::UTF8.GetBytes($json)`。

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
