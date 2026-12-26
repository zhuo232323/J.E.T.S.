# Changelog

本文件记录 jmcomic 上游与 HUD 的版本变化。HUD 自 1.0.0 起使用独立版本号（1.x），
上游 jmcomic 仍使用 2.x。2.7.0 之前的更新记录请见 GitHub Releases。

条目分类参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.0.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [2.10.0] - 2026-12-26

### Summary

本地库的「视频目录」升级成「视频库」：点进去是与 H 站搜索结果同一套卡片的视频列表，展示 `videos/`
里已下载和导入的视频（封面、时长、作者、播放量、日期、大小），可播放本地文件、看详情、复制链接，
详情里照样能点作者/TAG 跳到 H 站搜索。新增「导入视频…」：选本地视频文件或文件夹后先分析匹配——
文件名能识别出编号（`H1-<编号>-…`、`watch?v=<编号>`、`[<编号>]`、或开头连续数字）就直接按编号搜 H 站；
识别不出编号的按文件名清理出的标题与视频时长特征搜索匹配；匹配到的改名为 `H1-<编号>-<标题>.<后缀>` 并写入
作者/TAG/封面/时长，匹配不到的保留原文件名导入；文件复制进 `videos/`，不删除原文件，已在库的自动跳过。
工作流同时更新：`KEY.txt` 用完保留在本机复用，但绝不提交、推送或打包。

### Added

- `hud/video_import.py`：导入视频全流程——MP4 盒子解析（`mvhd`/`tkhd` 读时长与宽高，不依赖 ffprobe）、
  编号识别（`H1-409635-…`、`H1-…-<标题>-<序号>`、`hanime1.me/watch?v=`、`[409635]`、开头数字）、
  标题清理（去站名/扩展名/画质/中字等水印词）、H 站搜索匹配（编号直接搜编号；无编号按标题搜索并用
  `difflib` 相似度 + 时长差打分，阈值 0.52）、复制入库、`H1-<编号>-<标题>.<后缀>` 改名、
  `.hud/video_index.json` 元数据写入、已入库判断（文件名/路径/编号）与跳过。
- `hud/core.py`：`_video_dir`、`video_library`（改用 `video_jobs.library_videos` + `library.build_video_items`，
  补 `rel`、`memory`、`meta_missing`）、`_video_dialog` / `pick_video_files` / `pick_video_folder`、
  `_video_import_paths`、`analyze_video_import`、`start_video_import` / `_video_import_worker` /
  `_video_import_snapshot` / `video_import_snapshot`、`video_file`（只允许 `videos/` 下一层视频文件）。
  事件：`video_import`（进度）、`video_import_done`（结束并刷新库）。
- `hud/server.py`：GET `/api/video/library`、`/api/video/import`（导入快照）、`/api/video/local`（本地视频流，
  支持 Range / 206 / 416）；POST `/api/video/import/pick`、`/api/video/import/pick-folder`、
  `/api/video/import/scan`、`/api/video/import/run`；同步 `GET_PATHS` / `POST_PATHS`。
- `hud/web/app.js`：视频库视图（`enterVideoLibrary` / `leaveVideoLibrary` / `loadVideoLibrary` /
  `videoLibraryCardHtml` / `renderVideoLibrary` / `onVideoLibraryAction`）、导入弹窗
  （`openVideoImportModal` / `pickVideoImport` / `scanVideoImports` / `runVideoImport` /
  `updateVideoImportProgress` / `renderVideoImportResult` / `renderVideoImportPreview`）、
  `handleEvent` 的 `video_import` / `video_import_done` 分支、`bindUI` 中视频库与导入的全部绑定；
  `playLibraryVideo` 改走 `/api/video/local` 本地播放（不依赖 H 站令牌），播放器标注「本地视频」。
- `hud/web/index.html`：库页 `#btnOpenVideos` 文案改「视频库」，`#libraryContent` 内新增 `#libraryMain`
  包裹与 `#videoLibraryView` 视图（`#videoLibraryMeta`、`#btnVideoLibBack`、`#btnVideoLibRefresh`、
  `#btnVideoLibImport`、`#videoLibraryHint`、`#videoLibraryList`）。
- `hud/web/style.css`：`#videoLibraryList`、导入预览 `.vim-*` 样式。

### Changed

- `hud/video_jobs.py`：`VIDEO_SUFFIXES` 扩展为 `mp4/m4v/webm/mov/mkv/avi/flv/wmv/ts`；`_title_from_name`
  改用 `Path.stem`，避免带点的文件名截断标题。
- `hud/web/app.js`：`libraryItemOf` 同时查 `state.library` 与 `state.videoLibrary`；视频详情联网补全后
  同步刷新视频库列表；`library_changed` 事件在视频库打开时也会刷新视频库。
- `WORKFLOW.md`：发布流程改为 `KEY.txt` 用完保留、本机复用，绝不提交/推送/打包；`.gitignore` 已忽略
  `/KEY.txt`，发布前继续检查暂存区。

### Tests

- 新增 `test_video_import.py`（16 项：时长/宽高解析、编号识别、标题清理、编号直搜、特征匹配、
  时长不符警告、已入库跳过、导入改名与索引落盘、无编号保留原名等）、`test_video_import_route.py`
  （8 项：视频库/快照/选择/扫描/执行/405/本地 Range 与错误）、`test_video_library_ui.js`（视频库卡片、
  视图切换、播放/详情/复制、导入预览/进度/结果、事件分支）。
- 更新 `test_library_video_ui.js`（本地播放改走 `/api/video/local`，不再断言交给 `playHanime`）。
- 全量回归：89 个 Python 测试文件、29 个 JavaScript 测试文件全部通过；`node --check`、`check_html.py` 通过。

## [2.9.0] - 2026-12-26

### Summary

本地库把「修复文件树」「整理文件树」「删除重复车牌号本子」三个入口合并成一个「修复并整理文件树…」：
点一次先出合并计划，确认后一次完成重复车号合并、同本重复文件去重、空目录清理、目录名统一成
「标题 [JM车号]」与页号规范成 `00001.ext`。整理保留「本子文件夹 / 章节名（如有） / 0000X.ext」
的层级与页码，不再把章节拍平重编号。

### Changed

- 本地库只保留 `#btnTreeFix`（文案「修复并整理文件树…」）一个入口；旧的 `#btnTreeOrganize` 按钮与
  库删除菜单里的「删除重复车牌号本子」菜单项已移除，去重并入合并计划一起确认执行。
- `hud/treefix.py`：`organize_scan` / `organize` 不再把章节图片拍平到本子根目录（`flattens` 恒为空）；
  改为按目录规范页号（`_plan_dir_renumber` / `_apply_renumber_dir`）：`1.webp → 00001.webp`、
  `001.webp → 00001.webp`，保留原页码与缺页空洞；非数字文件名按自然顺序重编；重复页号顺延。
- 存在重复车号时只规划保留目录的改名，其余目录交给修复步骤合并，避免两份改到同一个目标名。
- 修复合并会把被合并目录里的独有文件记为 `move_base` 动作，`restore.py` 可完整还原（移回原目录并重建空目录）。
- 新增 `maintain_scan` / `maintain`：一次扫描、一次确认，所有动作记进同一个 `.hud-treefix/<时间戳>/manifest.json`，
  `restore.py` 可整批还原。

### Added

- 路由：`GET /api/library/tree-maintain-scan`、`POST /api/library/tree-maintain`；旧的 `tree-scan`、`tree-fix`、
  `tree-organize-scan`、`tree-organize`、`duplicates`、`delete-duplicates` 端点保留兼容，界面不再直接调用。
- `hud/core.py`：`HudApp.library_tree_maintain_scan()` / `library_tree_maintain()`（下载进行中拒绝）；
  `library_tree_organize_scan()` / `library_tree_organize()` 改为新语义。
- `hud/web/app.js`：`treeMaintainPlanHtml` / `openTreeMaintainModal` / `runTreeMaintain`，一个弹窗分区展示
  重复车号（保留/合并）、同本重复文件、空目录、目录改名与页号规范（每目录 from → to 明细）。

### Tests

- 新增 `test_treefix_maintain.py`；重写 `test_treefix_organize.py`、`test_tree_organize_route.py`、
  `test_treefix_ui.py`、`test_tree_organize_ui.py`、`test_library_dedupe_ui.js`。
- 全量回归：87 个 Python 测试文件和 28 个 JavaScript 测试文件全部通过（详见部署说明）。
- 真实下载库（297 本、约 2.4 万张图）只读扫描：重复车号 0 组、同本重复文件 0、空目录 0、页号需规范 0，
  仅 10 个目录名需把双空格规范成单空格；按新规则整理后 0 处需再处理（未改动任何图片内容）。

## [2.8.4] - 2026-12-26

### Summary

本地库现在会把已下载的 H 站视频一起列出来（可按标题 / 车号 / 作者 / TAG / 视频筛选、按 TAG 过滤），
视频详情与搜索页的解析结果都能看到作者与 TAG，点一下即可切到 H 站搜索同类或同作者作品。

### Added

- 本地库合并 `videos/` 下的已下载视频：视频卡片显示缩略图、大小与 `H1-<id>` 车号，支持播放、打开所在位置；
  库统计与筛选（标题 / 车号 / 作者 / TAG / 视频）覆盖视频，TAG 面板也包含视频 TAG。
- 视频详情弹窗展示缩略图、时长、作者、播放量、发布日期与可点 TAG，并提供「播放」「打开文件」；
  首次打开详情时若视频下载时未记录元数据，会重新解析公开页面并回填 `.hud/video_index.json`。
- 搜索页 H 站视频解析结果里的作者与 TAG 也可点击，直接带着 `query` 切到 H 站搜索。
- 下载完成的视频自动记录标题、时长、作者、TAG、播放量、发布日期与缩略图，供本地库与详情使用。

### Changed

- 本地库「视频目录」按钮打开 `videos/`；库搜索框占位提示补充「作者 / TAG / 视频」。

### Tests

- 新增 `test_library_video_ui.js`、`test_library_videos_core.py`；扩展 `test_library_index.py`、`test_video_jobs.py`、
  `test_hanime.py`。
- 全量回归：86 个 Python 测试文件和 28 个 JavaScript 测试文件全部通过。

## [2.8.3] - 2026-12-26

### Summary

修复 HUD 启动时的一个网络竞态：自动登录后的自动签到、后台网络测速和记忆清理会在 VPN 自动恢复完成前联网，
而那时本地代理 127.0.0.1:7890 还没起来，导致签到失败、测速失败以及图床被误判进入冷却。同时把 VPN 自动启动
从“等页面轮询 /api/vpn/status”提前到启动流程里。

### Fixed

- 启动时 VPN 自动恢复/自动启动在后台先拉起，自动登录、自动签到、后台网络测速和记忆清理都会先等 VPN 就绪
  （最长 90 秒），就绪后立即继续；没有待恢复 VPN、未开启自动启动或 VPN 模块不可用时不受影响。
- 等待 VPN 期间账号状态显示「登录中…」，日志记录「等待 VPN 自动恢复/启动完成后再自动登录」。
- 关闭 HUD 时，正在进行的记忆清理会立刻停下，不再在退出后继续反查作品详情。

### Tests

- `tests/manual/test_vpn_resume.py` 新增 12 个用例，覆盖等待/超时/停止、自动启动路径，以及自动登录/签到/测速/记忆清理的等待与退出。
- 全量回归：85 个 Python 测试文件和 27 个 JavaScript 测试文件全部通过。

## [2.8.2] - 2026-12-25

### Summary

参照开源项目 [Han1meViewer](https://github.com/misaka10032w/Han1meViewer) 的做法优化 H 站（hanime1.me）的搜索、
解析与播放：补齐站点原生筛选与卡片/影片元数据，缩略图改由本地代理加载，播放器支持在公开画质间切换，
并更准确地区分 Cloudflare 拦截、访问锁与服务故障。

### Added

- H 站搜索新增筛选栏（`#hanimeFilters`）：排序（最新上市 / 最新上傳 / 本日排行 / 本週排行 / 本月排行 / 觀看次數 /
  讚好比例 / 時長最長 / 他們在看）、类型（裏番 / 泡麵番 / Motion Anime / 3DCG / 2.5D / 2D動畫 / AI生成 / MMD /
  Cosplay / 新番預告）、发布时间、时长与「宽泛匹配」；条件保存在 `jmhud.hanimeFilters`，搜索与翻页沿用。
  `POST /api/hanime/search` 新增对应参数，只接受站点公开支持的选项值。
- 搜索结果卡片新增 AI 角标、时长角标、好评率 / 播放量 / 上传时间 / 作者等元数据与总页数显示（`max_page`）。
- 新增同源缩略图代理 `GET /api/hanime/thumb?url=...`：只允许 H 站 / hembed 图片域名，校验图片类型与大小并做内存缓存；
  前端不再直连外部图片，解决防盗链导致的缩略图缺失。
- 影片详情新增时长、作者、播放量、发布日期与标签，画质标签按来源 `size` 解析为 4K / 1080P / 720P / 480P 等。
- 播放器弹层新增画质切换条（`#playerQuality`）：在公开来源提供的多个画质间切换时重新换取同源令牌，并尽量保留播放进度。

### Changed

- 画质与来源解析更稳健：兼容 `source size/label` 与旧版 `label`；缩略图、搜索、解析请求都带自动重试。
- H 站被 Cloudflare 拦截、触发访问锁或服务暂时不可用时分别给出明确提示；`_hanime_hint` 对 429 / 503 也会附上换节点建议。
- 前端 H 站请求统一附带当前筛选条件；无可用画质、令牌过期、切换失败等情况都有对应提示。

### Tests

- 新增 `tests/manual/test_hanime_thumb.py`；更新 `test_hanime.py`、`test_hanime_search.py`、`test_hanime_search_ui.js` 等。
- 全量回归：85 个 Python 测试文件和 27 个 JavaScript 测试文件全部通过；HTML、JavaScript 语法与 Python AST 检查通过。
- 真实联网验证（本机 mihomo + 新加坡节点）：排序 / 类型 / 时间 / 时长 / 宽泛匹配筛选均返回结果；`hanime.inspect` 返回
  时长、作者、播放量、发布日期、标签与 4K / 1080P / 720P / 480P 画质；缩略图代理返回 `image/jpeg`。

## [2.8.1] - 2026-12-25

### Summary

修复 H 站（hanime1.me）挂代理仍超时或被 Cloudflare 拦截的问题：H 站搜索、解析、下载与流媒体播放统一走当前生效的
代理/VPN，VPN 全局模式真正切换 GLOBAL 出口节点，并用 Chrome TLS 指纹、自动重试与更明确的节点提示提高可用性。

### Fixed

- **H 站请求没走代理**：新增 `HudApp.hanime_proxy()`，按「VPN 运行中的本地端口 → `option.yml` 代理 → 系统代理」顺序
  选择可用代理；`POST /api/hanime/search`、`GET /api/video/inspect` 与 `VideoJobs` 的解析、下载、播放都改用该代理。
  之前 H 站搜索走直连，表现为 20 秒超时（`POST /api/hanime/search -> 400 (20008ms)`）。
- **Cloudflare 403 / 连接被重置**：`hud/hanime_search.py`、`hud/hanime.py` 改用 `curl_cffi` 的 `impersonate="chrome"`
  指纹，连接被重置或超时时自动重试 3 次；标题改从真实卡片节点解析，不再把时长、评分拼进标题。
- **VPN 全局模式不同步**：`hud/vpn.py` 在 global 模式下让 GLOBAL 出口节点与所选策略组节点保持一致
  （`_ensure_global` / `_set_global`），`_live_state`、`nodes`、`select`、`set_mode`、`apply_saved_selection`、
  `best_nodes` 都以 `GLOBAL.now` 为准；修复“挂了 VPN 仍走 DIRECT”的问题。
- **媒体流大 Range 请求被 CDN 断开**：`hud/video_jobs.py` 的 `_open_media` 改用 `curl_cffi` Chrome 指纹流式读取并带代理，
  保留标准库回退。
- **403 提示**：`hud/server.py` 的 `_hanime_hint` 会附上当前 VPN 节点，并建议换到新加坡/美国节点后重试。

### Tests

- 新增 `tests/manual/test_vpn_global.py`（11 项）、`test_video_media.py`（9 项）、`test_hanime_proxy.py`（9 项）；
  更新 `test_hanime_search.py`、`test_hanime.py`（Chrome 指纹、重试、标题解析）。
- 全量回归：84 个 Python 测试文件和 27 个 JavaScript 测试文件全部通过；HTML、JavaScript 语法与 Python AST 检查通过。
- 真实联网验证（本机 mihomo + 新加坡节点）：H 站搜索 20 条结果 2–4 秒返回，解析到 720p/480p 来源，
  流媒体 Range 请求返回 206 与正确字节；VPN global 模式切换与恢复通过。日本节点被 Cloudflare 403 拦截，需要新加坡/美国节点。

## [2.8.0] - 2026-12-25

### Summary

把 H 站（hanime1.me）公开影片搜索内置到搜索页，支持复制公开影片链接、加入下载队列与同源短期令牌流媒体播放；
原独立「视频」页并入「下载」页，顶栏恢复为 6 个页签。

### Added

- 搜索页新增范围切换（JM 漫画 / H 站视频），共用搜索框与搜索按钮；H 站结果展示标题、编号、公开链接与缩略图，
  每条提供「播放 / 下载 / 复制链接」入口，支持上一页 / 下一页翻页。
- `hud/hanime_search.py`：只解析公开搜索页面上的影片链接与缩略图，遇到登录、付费、DRM 或访问挑战时直接拒绝，
  不绕过任何限制；`hud/server.py` 新增 `POST /api/hanime/search`。
- 同源流媒体播放：`GET /api/video/play` 用已解析的公开直链换取短期令牌，`GET /api/video/stream?token=...`
  由本地服务代理转发并支持 Range 拖动；页面只接触同源令牌流，不直接加载外部媒体地址。令牌过期或源失效时可点「重试」重新解析。
- 搜索结果与下载页视频卡片都提供「播放」按钮；播放器弹层支持 Esc / 点击背景关闭。

### Changed

- 原「视频」页签移除，视频链接解析、下载任务与新增的播放按钮并入「下载」页（排在「定时任务」之前）；
  旧 `video` 页签名仍作为别名跳转到下载页。
- `hud/hanime.py`、`hud/video_jobs.py`：为播放令牌流补充解析缓存与来源校验；下载仍串行、关闭 HUD 不续传。

### Tests

- 新增 `tests/manual/test_hanime_search.py`、`test_video_stream.py`、`test_hanime_search_ui.js`；
  更新 `test_tabs_ui.js`（6 页签、视频栏并入下载页、`video` 别名）。
- 全量回归：81 个 Python 测试文件和 27 个 JavaScript 测试文件全部通过；HTML、JavaScript 语法和 Python AST 检查通过。

## [2.7.0] - 2026-12-24

### Summary

新增实验性「视频」页，沿用 2.6.3 的推荐刷新修复。

### Added

- 视频页接收 `https://hanime1.me/watch?v=数字`，从公开页面的 `video` / `source` 标签识别直链 MP4。支持独立排队、进度、取消，完成文件保存在 `videos/`，不会覆盖同名文件。
- 不支持 HLS、登录或受保护的媒体；仅供下载有权保存的内容。真实站点连接超时，尚未验证其当前 HTML 与 CDN。

### Changed

- 工作流增加一次性 GitHub PAT 推送与清理规范；视频和凭据文件不纳入 Git。

### Tests

- 新增解析器合成页面、下载队列合成文件、HTTP 接口和前端视频页的离线测试。
- 全量回归：79 个 Python 测试文件和 26 个 JavaScript 测试文件全部通过；HTML、JavaScript 语法和 Python AST 检查通过。

## [2.6.3] - 2026-12-24

### Summary

推荐页的「换一批」现在真的会换新：修复了常驻进程里搜索客户端缓存导致候选池永远不变的问题，
并让「换一批」优先避开上一批出过的本子；首次加载较慢时点「换一批」也不会再被静默吞掉。

### Fixed

- `hud\core.py`：推荐改用独立的轻量搜索客户端（`_recommend_http()` 每次按 `option.yml` 的修改时间重建，
  `new_jm_client(cache=False)`），不再复用带 `client.cache=True` 的封面客户端。此前常驻进程里
  `search_*` 结果被永久缓存，「换一批」的随机翻页永远命中同一批缓存，候选池恒定不变。
- `hud\core.py`：`_recommend_fetch(profile, turn=0)` 的页码改为按 `((turn + index) % 5) + 1` 在 1..5 页之间
  轮转（原来 `random.randint(1, 3)` 只在 3 个固定页面里打转且受缓存锁死）；`recommend(force=True)` 递增
  `_recommend_turn` 并记住上一批的 id（`_recommend_last_ids`，最多 200 条）。
- `hud\recommend.py`：`rank()` / `rank_local()` 新增 `exclude_ids` 参数，上一批出过的本子在排序后挪到后面、
  候选不够时再回填，避免「换一批」整批不动。
- `hud\web\app.js`：`loadRecommend(force)` 在 `state.recommendBusy` 时只有「换一批」（`force`）仍会发新请求
  （原来忙时直接 `return`，首次加载慢时点「换一批」没有反应）；请求期间禁用 `#btnRecRefresh`，结束恢复。

### Tests

- `tests/manual/test_recommend.py`：新增 `exclude_ids` 用例（避开上一批、全排除时回填、不传时排序不变）。
- `tests/manual/test_recommend_core.py`：新增 `RotatingClient` 桩，验证连续两次「换一批」结果不同且换了页；
  验证推荐客户端 `cache=False`（不命中缓存）。
- `tests/manual/test_recommend_ui.js`：新增忙时点「换一批」会再发 `/api/recommend?refresh=1` 且按钮恢复。
- 全量回归：`102` 个用例（77 Python + 25 JS）全部通过；`node --check`、`check_html.py`、AST 检查通过。

## [2.6.2] - 2026-12-20

### Summary

日志控制台现在会平滑跟随新日志：长行、连续多行、主动上翻后再回到底部都能正确跟随；
同时把“安装包和发布产物绝不包含个人信息”写进工作流，并给本地安装包构建加了发布前检查。

### Fixed

- `hud\web\app.js`：日志自动滚动改用“跟随状态 + 微任务合并 + 平滑滚动”。用户原本在底部时，
  追加换行后很高的日志行也不会再把跟随卡死；同一轮推送的多行合并成一次滚动；用户往上翻会暂停跟随，
  滚回底部后恢复；控制台收起后再展开，若原本跟随则重新贴底。
- `hud\web\style.css`：`.logs` 增加 `overscroll-behavior: contain`，避免日志滚到底后把滚轮传给外层页面。

### Changed

- `WORKFLOW.md`：新增第 9 节“发布产物 / 安装包：绝不包含个人信息”，明确安装包与 Release 附件不得带真实
  `option.yml`、`.hud/`、`downloads/`、`logs/`、`memory/`、KEY/token 等；安装包只能从
  `option.example.yml` 生成默认配置，构建前必须做白名单与个人信息预检。配套更新本地 `AGENTS.md`。
- 本地安装包构建器：增加 `-CheckOnly` 预检模式；编译前检查 staging 顶层、源码/工具目录和文本凭据特征，
  发现个人信息或敏感文件立即中止。

### Tests

- 新增 `tests/manual/test_log_scroll_ui.js`：高行跟随、连续多行合并、上翻暂停/回底恢复、平滑滚动防误判、
  无 `scrollTo` 退化路径。
- 全量回归：`77` 个 Python 用例、`25` 个 JS 用例全部通过；`node --check`、`check_html.py`、AST 检查通过。

## [2.6.1] - 2026-12-20

### Summary

作品详情弹窗里的「作品」「角色」现在可以点击，直接跳到搜索页按对应维度搜同类作品。

### Changed

- `hud\web\app.js`：`albumModalHtml()` 将作品、角色渲染为可点击按钮（`data-search-work` / `data-search-actor`），
  弹窗事件委托复用 `jumpSearch()`，分别切到「作品 / 角色」搜索维度。

### Tests

- 新增 `tests/manual/test_album_detail_ui.js`：作品/角色按钮渲染与转义、空字段不渲染、作品/角色跳转维度、
  弹窗点击委托。

## [2.6.0] - 2026-12-09

### Summary

两个新功能。老板键：在设置页录入一组全局组合键（默认 Ctrl+Shift+B），按一次把窗口隐藏到后台，
再按一次恢复；可在设置里随时换键，清空保存即关闭。整理文件树：库页新增「整理文件树…」（离线），
把目录名统一成「标题 [JM车号]」，并把本子里散落在分卷/章节子目录中的图片归并到本子根目录、
按顺序重编号；所有改名和移动都记清单，`restore.py` 可整体还原。

### Added

- `hud/hotkey.py`：全局快捷键模块。`normalize()` 统一组合键写法（修饰键排序、别名 ctrl/control、
  win/cmd/meta 等），`parse()` 返回 Win32 的 (modifiers, vk)，`BossKeyManager` 在独立线程里
  `RegisterHotKey` + 消息循环，注册失败（被占用/系统拒绝）抛 `HotkeyError`；仅支持 Windows。
- `hud/treefix.py`：`organize_scan()` 只读扫描（要改名的目录、要归并散图的本子），
  `organize()` 执行；改名/移动写进 `.hud-treefix/<时间戳>/manifest.json` 与 `restore.py`，
  `restore.py` 按倒序还原 `rename_dir` / `flatten` / `move` 动作。
- `hud/core.py`：`start_boss_key()` / `stop_boss_key()` / `apply_boss_key()` /
  `boss_key` 属性、`_toggle_boss_window()`（隐藏/恢复窗口）；`library_tree_organize_scan()` /
  `library_tree_organize()`（下载中拒绝执行，标题取本子记忆）；`settings()` 增 `boss_key`、
  `boss_key_default`，`save_settings()`/`save_prefs` 支持保存老板键。
- `hud/app.py`：建窗后 `start_boss_key()`；退出时 `shutdown()` 注销老板键。
- 接口：`GET /api/library/tree-organize-scan`、`POST /api/library/tree-organize`；
  `POST /api/settings` 增加 `boss_key`。
- 设置页「老板键」：点输入框直接按组合键录入，`#btnBossKeyDefault` 恢复默认；
  库页修复条新增 `#btnTreeOrganize`（「整理文件树…」），复用修复弹窗的样式。

### Tests

- `tests/manual/test_hotkey.py`：规范化/解析/注册占用/注销/消息回调。
- `tests/manual/test_treefix_organize.py`：扫描计划、dry_run 不动文件、改名+归并+去重+隐藏目录保留、
  清单与 `restore.py` 还原、整理后无剩余工作、目录不存在报错。
- `tests/manual/test_tree_organize_route.py`：两个接口的 200/405，下载中拒绝整理，标题从记忆读取。
- `tests/manual/test_tree_organize_ui.py`：入口在库页、老板键在设置页、前端函数与绑定存在。
- `tests/manual/test_import_settings.py`：FakeApp 补齐 `boss_key` 字段。

## [2.5.0] - 2026-12-09

### Summary

下载失败会被自动记录（默认开启，无开关）：整单失败记全部车号，部分失败只记失败的本子，
下完整后自动清除。「一键修复缺页」比对完成后，这些本子排在最前，库里也会提示「上次下载失败 N 本，
修复缺页时优先补」；定时任务的失败同样记入。

### Added

- `hud/download_failures.py`：失败记录存储（`.hud/download-failures.json`，保留 90 天、最多 500 条，
  同一车号重复失败只累加次数，记录标题/目录/错误/缺页数）。
- `hud/core.py`：`remember_download_failure()` / `forget_download_failure()` / `download_failures()`；
  下载任务结束（failed/partial/success）按结果维护清单；修复完成清记录，仍有失败则保留。
- `hud/repair.py`：`prioritize(needs, failure_ids)`，失败过的本子优先、其余按缺页数降序。
- 接口：`GET /api/download/failures`、`POST /api/download/failures/clear`。
- 库页修复条：`#repairFailureHint` 显示「上次下载失败 N 本，修复缺页时优先补」。

### Tests

- `tests/manual/test_download_failures.py`：记录/过期/上限/累加/清除、排序、任务结果维护、扫描标记。
- `tests/manual/test_download_failures_ui.py`：提示与事件接线。
- `tests/manual/test_routes_method.py`：新增两个接口的 200/405 校验。

## [2.4.0] - 2026-12-09

### Summary

本地库新增「修复文件树…」（离线）：把以前分散的「删重复车号 / 清空目录 / 合并文件」做成一个入口。
先只读扫描并给出计划，用户确认后才动文件；重复车号保留图片最多的一份，独有文件按内容哈希并过去，
另一份里重复的文件、同一本子内内容完全相同的文件、一个文件都没有的空目录都会被清掉。
所有被移除的内容先放进 `<下载目录>/.hud-treefix/<时间戳>/quarantine/`，附 `manifest.json` 和
`restore.py`，随时可以还原；隔离目录以 `.` 开头，库扫描会跳过。

### Added

- `hud/treefix.py`：离线文件树修复。`scan()` 只读出计划（重复车号、同本重复文件、空目录），
  `apply()` 执行并写隔离清单/还原脚本；重复车号按「图片最多 → 路径最短 → 最近修改」选保留目录。
- 本地库筛选条新增「修复文件树…」按钮，弹窗里分组展示计划（重复车号 / 重复文件 / 空目录），
  执行后刷新库并提示隔离区位置。
- 后端接口：`GET /api/library/tree-scan`、`POST /api/library/tree-fix`；下载进行中拒绝执行。

### Tests

- `tests/manual/test_treefix.py`：合成目录上验证扫描统计、合并、去重、清空目录、`restore.py` 还原、
  缺目录报错、下载中拒绝执行。
- `tests/manual/test_treefix_ui.py`：按钮在库页年龄确认之后、绑定与接口调用、弹窗包含隔离区提示。

## [2.3.4] - 2026-12-09

### Summary

下载任务被网络中断后，库里不再留下空的「0 页」目录：jmcomic 在下载第一张图之前
就先把本子目录和章节目录建好（`decide_image_save_dir(ensure_exists=True)`），
请求超时/断线后这些目录里一个文件都没有。现在任务开始前给下载目录拍快照，
任务结束（成功、失败、取消都算）后只删除「本次新建、且递归没有任何文件」的目录；
原有空目录、新目录里落了任意文件、以及并发任务正在写的目录都不会被删。

### Changed

- `hud\library.py`：新增 `dir_snapshot(base)`、`prune_new_empty_dirs(base, before)`、
  `begin_download()` / `end_download()` / `active_downloads()`；删除自底向上进行，
  父目录空了也会一并收掉。
- `hud\core.py` 的 `_download_worker()`：下载前记录 `option.dir_rule.base_dir` 的目录快照，
  任务结束后调用清理；清理掉的数量写进任务日志。
- `hud\schedule.py` 的 `_download()`：定时任务走同一条清理逻辑（下载前快照、结束后清理）。
- 并发保护：还有别的下载任务在跑时（手动队列或定时任务），清理直接跳过，
  避免删掉对方刚建好、还没来得及写图的目录。

### Fixed

- 网络中断后库里多出的空目录（在资源管理器里是空壳，库里可能显示成 0 页条目）。

### 测试

- 新增 `tests\manual\test_empty_dirs.py`：只删新建空目录、保留原有空目录与新目录里的文件、
  并发时跳过、缺目录容错、两条下载入口都真的调用了清理。
- 全量 `tests\manual\run_all.py --js`：92 个用例全部通过。

## [2.3.3] - 2026-12-09

### Summary

「一键修复缺页」的入口从下载页挪到本地库页：它比对的是库里的本子，放在库里更顺手；
下载页「新建下载」卡片只保留车号输入与队列操作，不再混一个按全库扫描的按钮。

### Changed

- `hud\web\index.html`：下载页移除「一键修复缺页 / 停止比对」那一行；本地库页的筛选条
  下方新增 `.lib-repair` 行，放同一组按钮与状态文字（`btnRepairScan`、`btnRepairScanStop`、
  `repairScanMeta` 三个 id 保持不变）。
- `hud\web\style.css`：新增 `.lib-repair` 布局（与筛选条同宽、按钮与说明文字一行排列）。
- `hud\web\app.js`：切到「库」页时顺带刷新修复扫描状态；按钮的点击绑定、排队逻辑、事件
  回填都没动，只是换了挂载位置。
- 测试：`tests\manual\test_repair_scan_ui.py` 校验按钮只在库页、位于年龄确认之后、绑定与
  切页刷新仍在、下载页无残留。

### Fixed

- 下载页与库页各自出现一份「修复」入口时容易点错：现在全库扫描只在库页，
  下载页只处理当前队列。

## [2.3.2] - 2026-12-09

### Summary

修复网络层的两处噪声与无效重试：域名进入冷却后，后续每次失败都会再打一条「图床进入冷却」，
一个慢域名就能把日志刷满；接口域名（日志里的 `/album?id=` 这类）也不会跳过冷却中的域名，
重试时继续撞已经判定不可用的线路，把一次请求拖到 20 秒以上。

### Fixed

- `hud\net.py`：`DomainHealth.fail()` 只在「刚进入冷却」时写一条 INFO 日志，冷却期间续期
  的失败不再重复打日志；`_patch_domain_choice()` 对图片域名和接口域名一视同仁地跳过冷却
  中的域名（只要还有可用域名可选）。
- 测试：`tests\manual\test_net.py` 补「冷却日志只打一条」「接口域名同样跳过冷却域名」
  「全部域名都在冷却时仍可选」三条断言。

## [2.3.1] - 2026-12-09

### Summary

修复两个问题：补缺失页不再改库里的目录形态（以前修一次就在平铺的本子目录里新建一层章节
目录，同一批图存两份、图片数虚高、阅读器只读到一份）；客户端关窗口/刷新断开长连接时，
服务端不再刷 500 和整段 ERROR 堆栈。

### Fixed

- `hud\repair.py`：新增 `album_layout()` 判断本子目录形态（flat/chaptered/mixed/empty）。
  flat（图片直接在本子根目录）和「章节目录不存在」的 mixed 本子，缺页直接平铺回本子根目录，
  不再按 `dir_rule` 新建章节目录；已有章节目录的 mixed/chaptered 本子照旧补进原文
  件夹。`download_missing()` 在下载失败或图片校验不通过时收掉为这一页新建的空目录。
- `hud\core.py`：路径冲突的提示由「章节目录重名，无法定位」改为「多页会写到同一个文件，已跳过」。
- `hud\server.py`：`BrokenPipeError`/`ConnectionAbortedError`/`ConnectionResetError`（含
  WinError 10053/10054/10058、errno 32/54/103/104/108）统一按「客户端已断开」处理：
  响应写失败记为 499 并标记关闭连接，不再落进通用异常分支记 ERROR；`_Httpd.handle_error()`
  同样识别，日志里最多一条 DEBUG。
- 测试：新增 `tests\manual\test_repair_layout.py`（平铺/混合/章节/空目录四种形态，规划不建
  目录、失败不留空目录）。

## [2.3.0] - 2026-12-09

### Summary

新增「推荐」页：用本地库里已有本子的 TAG、作者、系列算出口味画像，去站内搜同 TAG、同作者的本子，
打分、去重、排除已入库之后给出推荐；站内全部失败时退到记忆里「看过但没入库」的本子。首次进入需要联网，
结果缓存 30 分钟，「换一批」会重新取候选。

### Added

- `hud\recommend.py`：纯计算模块（画像 `build_profile`、打分 `rank`、离线兜底 `rank_local`、
  分类摘要 `summarize_categories`）；高频 TAG 降权，库里几乎人手一个的 TAG（同人/汉化/中文…）
  只给 0.25 倍分，同一作者最多 3 本，避免一个作者霸屏。
- `hud\core.py`：`HudApp.recommend()`（画像 → 前 4 个 TAG + 前 2 位作者各取一页 → 打分排序，
  结果缓存 30 分钟）；搜索复用封面用的轻客户端（单次 5 秒超时），候选页在 1~3 页之间随机，
  「换一批」能换到不同本子。
- `hud\server.py`：`GET /api/recommend`（`refresh=1` 跳过缓存，`limit` 限制 6~120）。
- `hud\web\index.html` / `app.js` / `style.css`：顶栏新增「推荐」页签（`#tab-recommend`），
  卡片沿用库卡片样式（`.album`），封面走 `/api/cover?w=360` 懒加载，可展开「推荐依据」查看画像，
  点卡片看详情、封面按钮直接下载；画像不足时提示先补 TAG。
- 测试：`test_recommend.py`（画像/打分/作者多样性/离线兜底）、`test_recommend_core.py`
  （主链路 + 缓存 + 离线）、`test_recommend_route.py`、`test_recommend_ui.js`；
  `test_tabs_ui.js` 同步为 6 个页签。

### Fixed

- 移动端 API 的搜索结果不带 `tags` 字段，按搜索词把 TAG 补进候选，避免这些候选打分为 0 被全部丢掉。

## [2.2.3] - 2026-12-09

### Summary

记忆文件夹默认不再按条数设上限，改为自动清理已经失效的信息：过期的搜索页、本子详情与封面，
官网已下架的本子，目标目录已不存在的导入记录，以及超期的导入失败记录。本地库里还在的本子详情
始终保留（缺页修复还要用它的页数）。界面上限输入填 `0` 即表示无上限，并新增「立即清理」。

### Changed

- `hud\memory.py`：四个上限默认值改为 `0`（无上限），`LIMIT_RANGES` 全部从 0 起；新增
  `prune_expired()`：按 TTL 清理详情/搜索页/封面/失败记录，删除目标已不存在的导入记录，
  并抽查「已下架」的本子详情（复用封面轻量客户端，网络出错不删）；`status()` 增加
  `unlimited`、`cover_ttl_days`、`failure_ttl_days`、`auto_prune`。上限仍可显式设置，设了才按条数裁剪。
- `hud\core.py`：后台线程 `memory-prune` 在启动 25 秒后清理一次，之后每 30 分钟一次；新增
  `prune_memory()` 与手动触发的 `POST /api/memory/prune`；退出时停掉清理线程。
- `hud\web\index.html`、`hud\web\app.js`：上限输入允许 0 并提示「0 = 无上限」，新增「立即清理」，
  状态行显示上次清理时间与清除条数。

### Fixed

- 记忆里残留的失效条目不会再长期占着（以前只能靠调低上限裁掉，默认 5000 条基本不会触发清理）。

### Tests

- 新增 `tests\manual\test_memory_prune.py`；更新 `test_memory_limits.py`、`test_memory_route.py`、
  `test_memory_ui.js`，覆盖无上限、TTL 清理、本地库保留、下架抽查、手动清理与路由。

## [2.2.2] - 2026-12-09

### Summary

搜索页排版改成和本地库一致的卡片网格，封面尺寸也和库缩略图一样（同宽 360、3:4）；日志里反复刷屏的
`GET /api/cover -> 404` 也修了：取不到的封面短时间不再重复请求，服务端同类 404 每分钟只记一条，并且
日志轮转遇到文件被占用时不再抛异常（以前会在 pythonw 下自我刷屏，日志能涨到几百 MB）。

### Changed

- `hud\web\app.js`：开启封面时 `renderOnline()` 输出与本地库 `.album` 同尺寸的卡片（`.result.card`，封面
  `/api/cover?id=...&w=360`，作者/分类/TAG 徽章，hover 出「详情/下载」），关闭封面时仍按原来的紧凑行排列；
  新增 `coverFailedRecently()`/`markCoverFailed()`：取不到封面的车号 15 分钟内不再请求，直接显示占位。
- `hud\web\style.css`：新增 `#searchResults.cards` 网格（`repeat(auto-fill, minmax(172px, 1fr))`、`gap:12px`）
  与卡片样式，列宽/封面比例/圆角与本地库 `.album` 一致。

### Fixed

- `hud\server.py`：`/api/cover`、`/api/thumb`、`/api/image`、`/favicon.ico` 的 4xx 不再逐条告警，
  同路径同状态 60 秒只记一条（带「同类重复已折叠」）；封面 404 响应带 `Cache-Control: public, max-age=180`
  负缓存，客户端 3 分钟内不会再来问同一张。
- `hud\logging_setup.py`：新 `_SessionFileHandler` 取代 `RotatingFileHandler`。轮转改名失败（Windows 上文件
  被另一个句柄占用）时原地截断继续写，写入异常只降级不抛；同时设 `logging.raiseExceptions = False`，
  避免 logging 把 traceback 再写回同一个日志文件（那是之前日志暴涨的根因）。
- `tests\manual\test_search_cards_ui.js`、`test_logging_rotation.py`、`test_http_noise_log.py`：分别覆盖
  卡片排版/封面宽度、轮转被占用、404 折叠。

## [2.2.1] - 2026-12-08

### Summary

修复本地库「页数显示存在异常」：库卡片上的页数按目录递归统计，但阅读器以前只列根目录的图片，于是
本子目录里又嵌了分卷/其它版本目录时，卡片写着 1064 张、点进去只能看到 362 张。现在根目录的图片
算第一章，每个有图片的子目录各算一章，阅读器能读完整内容，章节页数之和与库卡片一致。

### Fixed

- `hud\core.py`：`chapters()` 改为「根目录有图先出一章（`rel` = 本目录），再按自然序追加每个有图的
  子目录各一章」；隐藏目录与没有图片的子目录仍然跳过。以前只要根目录有图就只返回一章，子目录里的
  图片完全读不到。
- `tests\manual\test_reader_chapters.py`（离线）：单章、分卷、根目录+子目录混合、跳过隐藏/空目录、
  不存在的目录，共 5 个用例；并用真实下载目录核对 247 个条目，章节页数之和全部等于库卡片页数。

## [2.2.0] - 2026-12-08

### Summary

搜索页的本子封面点一下就能看大图（和点本地库封面一样），下载按钮只排队、不再把界面拽到「下载」页；本子详情新增「评论」区，能翻页看评论（含回评、剧透标记、点赞数），登录后还能在弹窗里直接发评论、回复某一条。另外把本地库的文件树整体审计了一遍（空目录、分卷嵌套、缺页、可疑文件名），异常清单见「部署说明」第五十一节。

### Added

- `hud\core.py`：新增 `album_comments(album_id, page)`（走 jmcomic 的 `client.album_pagination`，API 客户端可直接读，返回 `total`/`pages`/`items`，回评递归展开成 `replies`）与 `post_comment(album_id, content, reply_to=None)`（必须网页端客户端——API 客户端里 `album_comment` 直接未实现；未登录先报「请先在设置→账号登录」；空内容/超 500 字有校验；带 `reply_to` 时按回评接口提交）。新增 `_comment_http()`：网页域名用 `WebCheckin.resolve_domain()` 的探测结果（跟当前代理/VPN/直连开关一致），并复用 `JmModuleConfig.DOMAIN_HTML_LIST`；建不出客户端时抛可读错误。新增 `cover_original(album_id)`：原尺寸封面缓存到 `.hud\covers\<id>_orig.jpg`，只给大图预览用。
- `hud\webcheckin.py`：新增 `resolve_domain()` 公开当前可用网页域名（内部仍是原来的探测+6 小时缓存）。
- `hud\server.py`：新路由 `GET /api/comments?id=&page=`、`POST /api/comments`（body `id`/`content`/`reply_to`），`/api/cover` 支持 `orig=1` 取原尺寸封面；三个路径同步进 `GET_PATHS`/`POST_PATHS`。
- `hud\web\index.html` + `hud\web\app.js` + `hud\web\style.css`：搜索结果的封面可点开大图（`openLightbox`/`closeLightbox`，`Esc` 关闭、点遮罩关闭、「看原图」按钮切 `/api/cover?orig=1`）；本子详情弹窗顶部也加了封面（点开同为 `openLightbox`，封面关闭/取不到时整块隐藏）。本子详情（搜索结果弹窗与本地库详情共用）新增评论区：`commentsHtml()` 渲染列表（剧透、点赞、回评缩进、「回复」）、`loadComments()` 分页加载与「加载更多」、`setCommentReply()` 回评态、`postComment()` 发布后清空并重载第 1 页；未登录时输入框提示先登录。
- `tests\manual\test_comment_ui.js`（离线）：评论区 DOM、分页请求 URL、回评 payload、未登录提示、大图预览开关、详情封面入口等断言。
- `tests\manual\test_album_comments.py`（离线）：评论接口单测——`_comment_item` 递归映射、`album_comments` 的 total/pages 回退、空内容/未登录拦截、`post_comment` 的 trim/截断/reply_to、`_comment_http` 不被实例属性遮住。

### Changed

- `hud\web\app.js`：`startDownload()` 不再 `switchTab('download')`，只在当前页弹「已加入下载队列；进度见「下载」页」提示；批量下载/修复等其它入口行为不变。
- `tests\manual\test_search_pick_ui.js`：补断言「点下载后没有切到下载页」「提示指向下载页」。

## [2.1.0] - 2026-12-04

### Summary

网络连接再做一层控制：设置页「网络」里新增**三档网络开关**（直连 / 系统代理 / VPN 接管），
一点就切，切完立刻写进 `option.yml` 并重建连接，不用重启 HUD；「直连」档这次是**真直连**——
既清掉 `option.yml` 里的代理配置，也显式关掉 curl_cffi 的环境变量代理
（`trust_env=False`），机器上残留的 `HTTP_PROXY`/`ALL_PROXY` 不会再偷偷劫持流量。
停掉 VPN 内核后会自动把 `option.yml` 的代理回落到切走之前那档，避免留下指向本地端口的死代理。

### Added

- `hud\core.py`：新增 `set_network_mode(mode)`（`direct`/`system`/`vpn` 三档）：
  - `direct`：`option.yml` 写 `proxies: {}`，并打开显式直连开关；
  - `system`：写 `proxies: system`，跟随系统代理；
  - `vpn`：先确保 mihomo 内核在跑（没跑则按 `settings` 里的 `tun`/`system_proxy` 启动），
    再写 `proxies: http://127.0.0.1:<内核端口>`；写入失败会抛出可读错误，绝不假报成功。
  切换后立刻 `invalidate()`（重建 jmcomic 客户端）+ `network.invalidate_meta()`
  （清测速元数据缓存），旧出口不会继续生效；新入口 `POST /api/network/mode`（`hud\server.py`）。
- `hud\core.py`：`net_mode()` 返回值新增 `desired`（用户选的档位）、`trust_env`（当前是否
  显式直连）、`vpn_tun`（VPN 内核是否开了 TUN）。直连档但 TUN 开着时会在详情里提示「系统层
  流量仍会被内核接管」，不谎报直连。
- `hud\core.py`：`_restore_network_mode()` 启动时恢复显式直连开关（prefs 记的是 `direct`，
  或 `option.yml` 本来就没配代理时，直接按直连处理）。
- `hud\core.py`：`vpn_stop()` 联动——停内核前记下端口，停完发现 `option.yml` 仍指向该端口
  且模式是「VPN 接管」，就按 prefs 里记的 `network_fallback` 回落（没记就回落到系统代理），
  并同步重建连接，不留死代理。
- `hud\web\index.html` + `hud\web\app.js`：代理页顶部新增三档分段开关（直连 / 系统代理 /
  VPN 接管）与状态提示；顶栏状态胶囊同步显示当前档位，TUN 或不一致时给提示；切换期间按钮
  置灰防重复提交。原「恢复系统跟随 / 不用代理 / 手动代理」等手动入口全部保留。

### Fixed

- `hud\core.py`：`proxy_apply_async` 的 `run()` 里用了与外层闭包同名的局部变量 `value`
  （`value = str(value or "").strip()`），导致「不用代理」按钮必抛 `UnboundLocalError`，
  写不进 `option.yml`。已改名 `target`，同时切换后会记忆档位并清缓存。
- `hud\net.py`：直连现在真正生效——新增模块级 `set_direct()`/`trust_env()` 开关，keepalive
  会话在创建时显式传 `trust_env=False`；`close()`/`bump()` 会清掉线程本地会话，避免停用后
  继续复用已关闭的对象。新增 `resolve_proxies()`：字符串代理统一经 `ProxyBuilder.build_by_str`
  解析，和 jmcomic 主请求的代理口径一致。
- `hud\network.py`：`_meta()` 不再永久缓存 proxies——`invalidate_meta()` 会在切换后清掉，
  测速不再拿旧出口；`_get()` 改用 `requests.Session(trust_env=...)`，直连档的测速同样绕开
  环境变量代理。
- `hud\webcheckin.py`：`_probe()` 与主请求共用同一套代理解析，签到探测不再走错代理。

### Changed

- `hud\prefs.py`：`ALLOWED` 新增 `network_mode` / `network_fallback`，用于记住用户选的网络
  档位和停 VPN 后的回落目标。

## [2.0.19] - 2026-12-04

### Summary

设置页里的「更新内核库」会把 PyPI 上的新版 `jmcomic` 覆盖到本地 `src\`。旧实现是「先把
`src\jmcomic` 掏空，再把新包逐个文件拷过去」，只要中途出问题（磁盘满、杀软拦截、路径过长），
本地内核库就会停在一个连 `__init__.py` 都不全的半成品上，下次启动 HUD 直接 import 失败，
只能自己从 `.hud\backup` 里手动恢复。这次改成「整树换目录」：新包先拷到临时目录并校验，再用
一次 `os.replace` 换名顶上，失败自动把旧版本改名退回。同时解包时只取 `jmcomic/` 下的文件，
并在替换前核对 wheel 里的版本号与请求的版本一致，避免装错版本却报成功。

### Fixed

- `hud\core_update.py`：`_replace()` 重写为三步安全替换——`jmcomic.new-<pid>` 拷好并校验
  `__init__.py`／`__version__` 存在后，先 `os.replace(src, jmcomic.old-<pid>)`，再
  `os.replace(staging, src)`；第二步失败会自动把 `old` 退回，回滚也失败时保留旧目录并在报错里
  写明路径，进程结束前清理临时目录（回滚失败时保留 `old` 供手动恢复）。
- `hud\core_update.py`：`_extract()` 不再 `extractall()` 整包，改为按名字逐个
  `archive.extract(name, into)`，只解出 `jmcomic/` 下的文件（dist-info、包内其它条目不再落盘）。
- `hud\core_update.py`：`apply()` 现在始终校验 wheel 内版本与请求版本一致
  （`version_key(incoming) != version_key(target)` 即报「wheel 版本 X 与请求的 Y 不一致」），
  不再只在用户手动指定版本时检查。

### Tests

- 新增 `tests\manual\test_core_update_safe.py`：正常换目录、新包缺 `__init__.py` 拒绝覆盖、
  用旧实现对照复现「拷贝中途失败留下半成品」、`os.replace` 失败后旧版本退回、`_extract` 只解
  `jmcomic/`、wheel 版本与请求版本不一致时报错且不动本地库、版本一致时正常备份升级，以及
  源码级断言（不再出现 `extractall`、含按名解包与版本校验）。
- 全量回归：75 个用例全通过（56 Python + 19 Node），`check_html.py` 236 个 id 无重复。

## [2.0.18] - 2026-12-04

### Summary

输入法在全角状态下很容易打出 `１２３４５６` 这样的车号，而这类字符会被原样当成合法车号
发给站点，用户看到的只是「找不到本子」，并不是「车号只能是数字」；上标数字 `²`、带圈数字
`①` 这种 `str.isdigit()` 为真、却不是十进制数字的字符同样能混进去。定时任务的车号清单也有
同样问题，而且同一功能里两套行为（号段因为走 `int()` 反而会被规整）。另外，
`album_id_of()` 遇到 `[JM１２３４]` 这类目录名只能取出全角键，永远匹配不上搜索结果里的
ASCII 车号，这些其实已经入库的本子会漏标「已入库」。现在统一在入口把全角与阿拉伯-印度
数字规整成 ASCII，不属于十进制数字的字符直接拒绝。

### Fixed

- `hud\library.py`：新增 `ascii_digits()`（逐字符按 Unicode 十进制数字判定，`²`、`①` 这类
  返回 `None`），`album_id_of()` 与 `bare_id()` 用它规整车号；`BARE_ID_RE` 由 ASCII 的
  `[0-9]{4,}` 改为 `\d{4,}`，纯全角目录名也能识别。
- `hud\core.py`：`parse_ids()` 的普通车号与 `p`/`a` 前缀都先规整——`１２３４５６` 提交为
  `123456`，`JM１２３４` 提交为 `1234`，全角号段 `１２３４-１２３６` 展开成 ASCII，
  `²`、`①` 报「车号只能是数字」。
- `hud\core.py`：`album_folder_name()` 生成目录名时把车号规整成 ASCII，不再产出
  `[JM１２３４]` 这种目录；非数字车号（章节号 `p123`）仍不追加标记。
- `hud\schedule.py`：`_normalize_ids()` 对任务车号清单按同样规则规整（`１２３４` → `1234`，
  `٣٥٠٢٣٤` → `350234`，`²` 报「车号格式不正确」），号段仍按原逻辑展开并受 20 个上限约束。

### Tests

- 新增 `tests\manual\test_id_digits.py`：`ascii_digits`、`parse_ids`、`album_folder_name`、
  `album_id_of`/`bare_id`、定时任务 `_normalize_ids` 五组断言，并用旧逻辑对照说明
  `str.isdigit()` 确实会放行全角数字；还在临时目录里造 `[JM１２３４]` 目录，验证它既进得去
  车号索引、也能让搜索结果标出「已入库」。
- 全量回归：74 个用例全通过（55 Python + 19 Node），`check_html.py` 236 个 id 无重复。

## [2.0.17] - 2026-12-04

### Summary

搜索页的结果偶尔会和输入框里的关键词对不上：连着搜两次（或搜完马上点榜单、快速翻页）时，
先发出的旧请求如果后返回，会把新结果整页盖掉——列表显示的是上一个关键词的内容，
「已入库」标记和「下载」按钮也跟着错位；悬浮按钮「刷新」在搜索已被替换后同样会覆盖新结果。
现在给搜索链路加了请求代次，旧响应一律丢弃。另外修掉一处「输入被吞」：任务运行期间按页推送
的进度事件会反复把正在下载的车号写回输入框，用户手动输入新车号时会被逐个字符覆盖。

### Fixed

- `hud\web\app.js`：新增 `state.searchSeq` 请求代次，`doSearch()`、`doLocalSearch()`、
  `doRanking()` 在提交时递增、响应（含失败分支）回来时校验，慢的旧响应不再覆盖新结果，
  被取代的请求失败也不再弹错、不再改页签提示。
- `hud\web\app.js`：`doSearch()` 在提交时就把搜索维度与排序记下来（原先在响应回来时才读
  下拉框，用户中途改过就记错）；`gotoPage()` 改用上次搜索记录的维度/排序，并在「搜索已被
  替换」时丢弃翻页结果。
- `hud\web\app.js`：悬浮按钮「刷新」（`refreshSearchResults()`）同样校验代次与
  `state.lastSearch` 身份，搜索被替换后不再覆盖数据、不再提示「已刷新」。
- `hud\web\app.js`：`updateTask()` 只在「输入框为空」或「内容仍是上次同步进去的值」时才把
  正在下载的车号写回 `#downloadIds`（进度事件按页推送，原先会抹掉用户正在输入的车号）；
  提交下载后清空输入框并重置 `state.taskIdsSynced`。

### Tests

- 新增 `tests\manual\test_search_race.js`：用可手动兑现的 Promise 制造乱序返回，覆盖新旧
  搜索交错、旧请求失败、维度/排序记录、翻页被取代、刷新被取代与静态接线；该测试也能对着
  旧版 `app.js` 跑出失败（`node tests\manual\test_search_race.js <app.js 路径>`）。
- 新增 `tests\manual\test_task_input_ui.js`：任务进度事件不覆盖用户输入、空输入框同步、
  修复任务不回写、提交下载后重置同步权；同样支持传旧版路径复现。
- `tests\manual\run_all.py --js`：73 个用例全通过（55 Python + 18 Node），失败 0；
  `check_html.py` 236 个 id 无重复。

## [2.0.16] - 2026-12-04

### Summary

对「补回缺失页面」做了一轮针对性加固。之前的实现有 5 个可复现的缺陷：两话目录名归一化后
相同时会静默丢页、任务还报成功，用户永远修不好；章节层目录按当前接口数据重算，站点改过
标题就会把整章重下一遍（旧文件还留着，库里图片数虚高）；「整本没读到」和「某页没补回」
混成一个计数，提示成「有 1 页没能补回」；中断写入留下的半截文件被当成已下载，之后永远
不再补；`parse_rels` 漏挡结尾的 `/..`，手工构造请求时能把缺页写到下载根目录里。

### Fixed

- `hud/repair.py`：`plan()` 会发现「两个不同的页算出同一个目标路径」——章节目录名重名时
  给后来者加车号后缀（`第01话_ 前篇-<photo_id>`），仍无法区分的（同一章内两页同名）收进
  返回值的 `conflicts`，不再 `continue` 静默丢页；任务据此报 `partial` 而不是成功。
- `hud/repair.py`：新增 `_align_chapter_dir()`，章节目录先向磁盘现状对齐（同名、归一化同名、
  序号相同），站点改过章节标题或增删章节时复用已有目录，不再整章重复下载。
- `hud/repair.py`：新增 `is_usable_image()`，按图片头与结尾标记（jpeg 的 `FFD9`、png 的
  `IEND`、gif 的 `0x3B`、webp 的 RIFF 长度字段）判断文件是否完整；`existing_variant()` 与
  下载后校验都改用它，中断写入的半截文件会被重新下载。≥64KB 但缺结尾标记的仍算可用，
  避免误伤被第三方工具改写的大文件。
- `hud/repair.py`：`parse_rels()` 拒绝任何含 `..` 段的路径（原来漏挡 `[JM123456]/..`，
  重定基后本子目录会变成下载根目录）。
- `hud/core.py`：`_repair_worker()` 把「本子读取失败」「页没补回」「章节目录重名无法定位」
  分开计数，失败文案由新增的 `_repair_failure_text()` 生成，不再把整本失败说成「1 页」；
  冲突页计入 `task.total` / `task.failed` 并把任务置为 `partial`。

### Tests

- 新增 `tests\manual\test_repair_hardening.py`：重名章节加后缀后四页路径唯一、同章重名页
  上报冲突、磁盘章节目录按序号对齐、半截文件判定（jpeg/png/gif/webp 正反例）、下载结果
  校验、`parse_rels` 穿越路径、失败文案与 worker 接线。
- `tests\manual\test_repair.py` 的测试数据改成真实图片字节（新校验要求图片头与结尾标记）。
- `tests\manual\run_all.py --js`：71 个用例全通过（54 Python + 17 Node），失败 0；
  `check_html.py` 236 个 id 无重复。

## [2.0.15] - 2026-12-04

### Summary

一轮「全面体检」：把并发状态、落盘失败语义、接口方法与错误响应、VPN 退出行为、窗口最小
高度这几类「平时看不出来、一到边界就出问题」的缺陷一起修掉。重点是状态文件（`auth.json`、
`option.yml`、`checkin.json`）的读-改-写不再互相覆盖、写失败不再假装成功；退出 HUD 不再
误杀由命令行启动的 VPN；窗口拉矮不再把主区域挤成 0 高度。

### Fixed

- `hud/core.py`：`auth.json` 的读-改-写加锁（`_AUTH_CACHE_LOCK`）并改原子写，登录写
  cookies 与切换「自动登录」同时发生不再丢字段；`set_auto_login()`、`clear_account()`
  也纳入 `_account_lock`。
- `hud/core.py`：退出登录写 `option.yml` 失败时抛「退出登录失败：…」，不再返回成功导致
  重启后旧登录态「复活」。
- `hud/core.py`：`save_settings()` 全程持 `_settings_lock`、`option.yml` 改原子写，两个
  设置请求同时提交不会再丢字段或写坏文件。
- `hud/checkin.py`：`run()` 在 `finally` 统一复位 `_busy`，运行中/结果/异常任一步落盘失败
  都不会让签到永久卡住；落盘错误转成可重试的 `CheckinError`；中间文件名带 pid 防撞。
- `hud/vpn.py` + `hud/core.py`：退出 HUD 只在「run.json 的 owner 是自己」或本进程子进程
  仍在跑时才停止内核，由 `_tools\vpn_cli.py` 等外部 owner 启动的 VPN 不再被误杀；自动
  恢复失败不再清掉恢复标记，下次启动仍会继续尝试。
- `hud/server.py`：`/api/events` 改用 `EventBus.snapshot()` 原子取「序号 + 事件」，轮询
  不再重复投递；已知路径用错方法返回 `405` 并带 `Allow` 头（原来一律 404）；请求体不是
  JSON 对象返回 `400`「请求体必须是 JSON 对象」（原来 500 并回显内部异常文本）；500 只回
  「服务器内部错误，请查看 HUD 日志」；`Server.stop()` 关闭监听 socket 并等线程退出，
  端口立即释放且可重复调用。
- `hud/core.py` + `hud/app.py` + `hud/web/style.css`：窗口最小高度从 84 改成分模式——
  普通模式 260（标题栏 46 + 页签 40 + 控制台 132 + 一行内容），精简模式仍是 84，切换时
  按 DPI 缩放改 winforms 的 `MinimumSize`；极矮窗口下 CSS 兜底先让出控制台与页签，主区域
  不再被挤成 0 高度。

### Tests

- 新增 `tests/manual/test_state_consistency.py`（8 用例）：并发读改写不丢字段、原子写失败
  不留 `.tmp`、退出登录落盘失败报错、`save_settings` 串行、签到三种落盘失败都能复位 busy。
- 新增 `tests/manual/test_window_layout.py`（9 用例）：常量与 `app.py`/CSS 接线、首次交互
  应用普通最小高度、DPI 缩放、精简往返、后端无 `MinimumSize` 时降级、最小高度可用。
- 新增 `tests/manual/test_routes_method.py`：路由表与源码字面量一致（28 GET / 65 POST）、
  事件轮询不重投、405 + `Allow`、非对象请求体 400、内部错误 500 不回显、`stop()` 后端口
  立即可复用且幂等。
- 扩展 `tests/manual/test_vpn_resume.py`（11 用例）：恢复失败保留标记、外部 owner 不被停、
  自己的 run.json 会停并记恢复标记、无 owner 的旧 run.json 不动。
- `tests\manual\run_all.py --js`：全绿（53 Python + 17 Node，共 70 个）；`check_html.py`
  236 个 id 无重复。

## [2.0.14] - 2026-12-04

### Summary

修复「开机自启」写入失败时把临时文件 `JMComicHUD.cmd.tmp` 留在 Windows 启动文件夹的问题。
启动文件夹顶层的文件会在每次开机时被系统执行或打开，而 `.tmp` 没有关联程序，于是每次
开机都弹出「你要如何打开这个文件？」。现在启动项改用子目录里的中间文件原子写入，任何
失败/中断都不会留下残留，HUD 启动与开关自启时也会顺手清掉旧版遗留文件。

### Fixed

- `hud/vpn.py`：`_atomic_write()` 新增 `tmp_dir` 参数，写入失败或中断时在 `finally` 里
  删除中间文件并收掉临时目录；`os.replace` 被杀软/索引器短暂占用时重试 3 次。
- `hud/vpn.py`：开机自启项改经 `Startup\.jmhud-tmp\` 子目录原子写入（启动文件夹只处理
  顶层项，子目录里的残留不会被开机执行）。
- `hud/vpn.py`：新增 `cleanup_autostart_leftovers()`，开关自启时都会先清理并把清理结果
  写进日志；旧版正是「启用时写入失败 + 不清理」才留下 `.cmd.tmp`。
- `hud/core.py`：HUD 启动时调用一次 `cleanup_autostart_leftovers()`，老用户不点自启开关
  也能自动恢复。

### Tests

- `tests/manual/test_vpn_ops.py`：新增 5 个用例——启用时清掉旧 `.cmd.tmp` 且启动文件夹
  只剩 `JMComicHUD.cmd`、取消自启清掉顶层与子目录残留、模拟 `os.replace` 失败后启动
  文件夹不留任何文件且报「写入启动项失败」、清理接口返回被删路径且可重复调用、HUD 启动
  接线断言。
- 真实环境自检：在真实 `Startup\` 里造旧 `.cmd.tmp` → 清理函数删掉它；新的原子写不在
  该目录留 `.jmhud-tmp`；检查后启动文件夹只剩 `desktop.ini`。
- `tests/manual/run_all.py --js` 全绿；`check_html.py` 无重复 id。

## [2.0.13] - 2026-12-04

### Summary

修复「缺页修复」在扫描/规划阶段会凭空创建标准目录（本子同名空文件夹、多章节
章节空文件夹）的问题，并顺带把本地库里已经存在的这类空壳与简繁重复目录安全
移出（可回滚）。修复路径规划不再触发 jmcomic 隐式建目录，只有真正下载缺页时
才创建目标目录。

### Fixed

- `hud/repair.py`：路径规划改用纯计算入口（`decide_image_save_dir(..., ensure_exists=False)`），
  不再经由 `decide_image_filepath()` 的隐式 `mkdir` 副作用创建标准本子/章节目录；
  只有 `download_missing` 真正写缺页时才创建目标父目录。
- 本地库清理：把历史上被这些空壳与简繁重复目录占用的 48 个目录移出库（移动备份，
  非删除），库恢复正常文件树（顶层 217 个目录、无空树、无重复车号）。

### Tests

- `tests/manual/test_repair.py`：真实 `JmOption` 下单章节/多章节路径规划均不建目录；
  `plan` 整段扫描不创建标准下载根/本子/目标目录；纯计算路径重定基正确。
- `tests/manual/run_all.py --js` 全绿；`check_html.py` 无重复 id。

## [2.0.12] - 2026-11-29

### Summary

全面审计「库」模块的数据刷新、详情补全、文件操作反馈与窄窗布局。修复补 TAG 重复/假成功、
并发扫描旧响应覆盖新状态、后台刷新清空勾选、详情异步串窗、官网页数覆盖本地张数、输入弹窗
重复提交、目录变化后库页不更新、读取失败残留危险状态、封面失败无占位及最小窗口横向溢出。

### Fixed

- `hud/core.py`：补 TAG 后台任务只广播一个终态事件；扫描异常保留 `ok=false` 与错误原因，
  不再紧跟一个假的成功终态。
- `hud/web/app.js`：库扫描加入请求代次，过期响应不落状态；刷新时保留仍存在的勾选，
  读取失败时清空旧列表、统计与选择并禁用危险操作。
- `hud/web/app.js`：库详情补全使用「目录 + 请求代次」隔离异步回包；官网页数写入 `expect`，
  本地 `count` 保持真实图片数并重算 `missing`，作者/TAG 回写当前列表。
- `hud/web/app.js`：重命名/新建输入弹窗增加提交锁和弹窗代次，连续回车不会发出重复请求，
  旧请求也不会关闭后来打开的弹窗。
- `hud/web/app.js`：库页激活时响应 `library_changed`，下载、导入、重命名或删除完成后自动刷新；
  补 TAG 失败只提示错误，不再按成功路径重新扫描。
- `hud/web/app.js`、`hud/web/style.css`：封面加载失败显示「暂无封面」；720px 以下工具栏与
  列表操作按钮换行，删除菜单和四个操作按钮不再溢出 HUD。

### Tests

- 新增 `tests/manual/test_library_audit.py` 与 `test_library_audit_ui.js`，覆盖终态唯一性、异常语义、
  扫描竞态、选择保留、详情串窗、页数语义、重复提交、目录事件与失败状态清理。
- `tests/manual/run_all.py --js`：67 个用例全通过（50 Python + 17 Node）；
  `check_html.py` 236 个 id 无重复。真实 Edge 在 940px 与 520px 窗口验证无横向溢出。

## [2.0.11] - 2026-11-29

### Summary

修 2.0.10 的「删除重复车牌号本子…」一点就报错：报告接口只注册了 GET，前端却带着空 body
去调，`api()` 于是发成 POST，服务端在 `_api_post` 末尾返回「未知接口」404，菜单一打开就失败。
现在报告查询走 GET，删除仍然走 POST。

### Fixed

- `hud/web/app.js`：`openDuplicatesModal()` 改成 `api('/api/library/duplicates')`（GET）。
  `api(path, body)` 的规则是「给了 body 就 POST」，空对象 `{}` 也算给了。

### Tests

- 新增 `tests/manual/test_library_dedupe_route.py`：`GET /api/library/duplicates` 返回 200、
  `POST /api/library/delete-duplicates` 返回 200，且 `POST /api/library/duplicates` 必须是 404
  （把这次的错误调用方式锁进回归）。
- `tests/manual/test_library_dedupe_ui.js`：报告接口必须按 GET 调（body 为 `undefined`）、
  删除重复接口必须按 POST 调，并断言 app.js 里不存在带 body 的报告调用。

## [2.0.10] - 2026-11-29

### Summary

库页的「删除」按钮多了一个下拉选项「删除重复车牌号本子」：同一个车牌号在库里存了多份目录时，
保留最完整的一份，其余一次性移入回收站（可从回收站恢复）。保留规则是「页数齐全 → 图片多 →
占用大 → 时间新」，删除前会列出每一组的保留与删除明细让用户确认。

### Added

- `hud/library.py`：新增 `human_size()`、`_duplicate_rank()` 与 `duplicate_groups()`，按车号分组
  并排出最该保留的一份；没有车号的目录不参与，单目录不成组。
- `hud/core.py`：抽出 `_library_entries()`（本地库扫描 + 记忆合并，列表与去重共用）；
  新增 `library_duplicates()`（只读报告：分组、可清理数量与占用）与
  `delete_library_duplicates()`（服务端重新扫描，不信任前端传来的目录名）。
- `hud/server.py`：新增 `GET /api/library/duplicates` 与 `POST /api/library/delete-duplicates`。
- `hud/web/index.html` / `style.css` / `app.js`：删除按钮改成「删除 + ▾」分离按钮，下拉菜单含
  「删除选中（N 个）」与「删除重复车牌号本子…」；新增 `.menu` / `.split` 样式与
  `toggleLibDeleteMenu()` / `closeLibDeleteMenu()` / `duplicateMeta()` / `openDuplicatesModal()`，
  点击菜单外自动收起，确认弹窗列出 `保留：` / `删除：` 明细。

### Tests

- 新增 `tests/manual/test_library_dedupe.py`：分组保留规则（完整性优先、图片数/大小/时间兜底）、
  无车号不参与、单目录不成组、报告结构、只删多余目录、`ids` 过滤、无重复时抛错、扫描失败返回空报告。
- 新增 `tests/manual/test_library_dedupe_ui.js`：菜单项文案与禁用态随选中数量变化、箭头开合与
  `aria-expanded`、点空白处关菜单、确认弹窗的保留/删除明细、确认后调用去重接口并刷新库列表、
  无重复只提示不开弹窗、接口失败的提示，以及 HTML / CSS / 事件绑定的静态接线。

## [2.0.9] - 2026-11-29

### Summary

搜索页右下角新增两个悬浮按钮，不随结果滚动：「刷新」直接强制联网重取当前页（榜单按当前榜单重取、
本地检索按当前关键词重跑），刚下完一本时点一下就能把「已入库」状态刷新出来；「回到顶端」在向下
滚动超过一屏后出现，一键回看顶部结果。两个按钮只在搜索页签、且已经有搜索结果时显示。

### Added

- `hud/web/index.html`：新增 `.fab-stack#searchFab`（内含 `#btnFabRefresh` / `#btnFabTop`），放在 `.main`
  里绝对定位，不跟着页签内容滚动。
- `hud/web/style.css`：新增 `.fab-stack` / `.btn.fab` 悬浮胶囊按钮样式，含 `[hidden]` 兜底规则与
  窄窗口（≤560px）的紧凑尺寸。
- `hud/web/app.js`：新增 `searchPanel()` / `updateSearchFab()` / `scrollSearchToTop()` /
  `refreshSearchResults()`；搜索页签滚动、渲染结果、翻页、切换页签后都会更新按钮状态；
  新搜索与翻页自动把结果滚到顶部，刷新则保留滚动位置。
- 刷新按钮请求期间禁用并显示忙碌态，避免连点重复发请求；平滑滚动不可用时自动回退为直接归位。

### Tests

- 新增 `tests/manual/test_search_fab_ui.js`：按钮只在「搜索页签 + 已有结果」时出现、滚动超过 200px
  才出现「回到顶端」、回到顶端调用平滑 `scrollTo({ top: 0 })` 并同步收起、刷新沿用上次搜索参数
  （而不是输入框里刚敲的字）并带 `force: true`、榜单刷新参数、本地模式刷新走 `/api/local`，
  以及 HTML / CSS / 事件绑定的静态接线。

## [2.0.8] - 2026-11-29

### Summary

修「界面看起来是旧的、新功能像没生效」：HUD 窗口不会跟着 `hud\web` 里的界面文件更新，
一直跑着启动那一刻加载的页面。现在 `/api/status` 带上界面文件指纹（`web_build`），
页面自己对比，发现不一致就自动重新加载；窗口在后台时等回到前台再重载，不打断操作。
另外 `/api/status` 还带上磁盘上的版本号（`version_disk`），比运行版本新时在「运行信息」
里提示「重启 HUD 生效」，设置页也多了「重新加载界面」按钮。

### Fixed

- `hud/core.py`：新增 `web_build()`（`hud/web` 下 `index.html` / `app.js` / `style.css`
  的内容 sha1 指纹）与 `version_on_disk()`（读磁盘上 `hud/__init__.py` 的版本号），
  两者随 `/api/status` 一起返回。
- `hud/web/app.js`：`renderStatus()` 比对指纹，和 `localStorage['jmhud.webBuild']` 不一致时
  自动重载页面（`reloadUi()`，重载前提示一次）；页面处于后台时先记成待重载，回到前台再执行。
- `hud/web/app.js`：运行信息里磁盘版本与运行版本不一致时，紧跟「HUD 版本」显示
  「磁盘版本 x（重启 HUD 生效）」。
- `hud/web/index.html`：设置页「运行信息」新增「重新加载界面」按钮；本地库显示开关的
  提示文案补上「详情」按钮（列表排列时固定在行右侧）。

### Tests

- 新增 `tests/manual/test_web_build.py`（12 个用例）：指纹对三个静态文件的内容变化敏感、
  内容不变时稳定、与文件无关的文件不影响、文件缺失不抛错；磁盘版本号解析（单双引号、
  缺失文件、没有版本号）与默认指向当前包；`status()` 里确实带上了这两个字段。
- 新增 `tests/manual/test_web_build_ui.js`：第一次只记录指纹不重载、指纹相同不重载、
  指纹变化重载一次并提示、后台窗口延迟到回到前台重载、版本一致时不出现「磁盘版本」行、
  磁盘版本更高时提示重启且不重载。

## [2.0.7] - 2026-11-29

### Summary

修搜索页「已入库」标记偶尔丢失：记忆缓存命中后的后台校验刷新，或者刚下载完/导入/改名之后，
结果列表里的绿色边框、徽章和「重新下载」会变回普通样式。现在后台刷新推给前端的数据本身带标注，
库目录一变后端还会推 `library_changed` 事件，前端只就地改受影响的那几张卡片，不整页重绘
（滚动位置和已经加载的封面都保留）。

### Fixed

- `hud/core.py`：`_search_refresh_bg()` / `_album_refresh_bg()` 推给前端的 `memory_refresh`
  事件改为标注后的数据（记忆里仍存原始条目，只影响界面）。以前搜索记忆缓存 15 分钟后一刷新，
  整页「已入库」标记就全没了；详情弹窗也会从「重新下载」变回「下载」。
- `hud/core.py`：新增 `_publish_library_change(reason)`：作废 60 秒的车号缓存，并把最新车号集合
  以 `library_changed` 事件推给前端。`conclude_task`（下载结束）、`rename_library`、`delete_library`、
  `append_library_ids`（补车号）、导入结束都会调用。库路径不可用时只清缓存、不推事件，避免误清空界面。
- `hud/web/app.js`：新增 `updateResultCard()` / `applyLibraryIds()`，收到 `library_changed` 时
  只改对应卡片的 `inlib` 类、徽章和按钮文案（打开着的详情弹窗也同步），不再整页 `renderOnline()`。
- `hud/web/app.js`：徽章 `title` 在拿不到目录名（`library_rel` 为空）时不再出现「本地库已有：」这种空冒号。

### Tests

- 新增 `tests/manual/test_search_inlib_refresh.py`（7 个用例）：搜索/详情后台刷新推送的数据带
  `in_library` 而记忆里仍存原始数据；`_publish_library_change` 清缓存、推最新车号、库路径不可用不推、
  空库推空列表。
- 新增 `tests/manual/test_search_inlib_refresh_ui.js`：`library_changed` 后卡片加/去徽章与 `inlib` 类、
  按钮文案切换、详情弹窗同步、重复推送不产生变化、缺 `.sub`/按钮的卡片不抛错。
- `tests/manual/test_naming.py` 的 `FakeApp` 补上 `events` 与 `_library_ids_cache`（`append_library_ids`
  现在会广播库变化）。

## [2.0.6] - 2026-11-29

### Summary

修复搜索页多选下载：勾选超过 5 本时「下载选中」不再变灰，会像下载页手动输入一样，
把这一批按每任务最多 5 本平均拆成多个任务。1.9.3 的后端拆分逻辑一直是对的，
问题出在搜索页前端还留着「一次最多 5 本」的旧拦截。

### Fixed

- `hud/web/app.js` 新增 `MAX_SUBMIT_IDS = 200`，与 `hud/core.py` 的单次提交上限对齐。
- `updateSearchPicked()`：上限判断从写死的 `5` 改为 `MAX_SUBMIT_IDS`；选中 6～200 本时
  「下载选中」保持可用，超过 200 本才禁用并提示「一次最多 200 本」。
- `downloadPicked()`：删掉「超过 5 本就 toast 报错返回」的分支，改为只在超过 200 本时拒绝；
  其余数量原样写入 `#downloadIds` 交给 `startDownload()`，由 `/api/download` 拆任务后提示
  「已平均拆成 N 个任务（每个最多 5 个）」。

### Tests

- 新增 `tests/manual/test_search_pick_ui.js`：选中数文案与按钮状态（0 / 5 / 12 / 200 / 201 本）、
  12 本放行且 id 原样透传、201 本拦下并提示 200 上限、多任务拆分 toast。
- `run_all.py` 45 个 python 文件全通过；12 个前端 UI 测试全通过；`node --check` 与
  `check_html.py`（227 个 id）无错误。

## [2.0.5] - 2026-11-29

### Summary

搜索结果里已入库的本子终于能一眼认出来了：整条卡片换成绿色边框 + 左侧高亮条，
「已入库」三个字仍在车号后面，按钮依旧是「重新下载」。

### Changed

- `renderOnline()` 给已入库的结果卡片加 `inlib` 类（`<div class="result inlib">`），未入库的不受影响。
- `style.css` 新增 `.result.inlib`：绿色边框、淡绿底、`box-shadow: inset 3px 0 0` 左侧高亮条；
  hover 时边框与底色再亮一档，避免和 `.result:hover` 的灰色态打架。

### Tests

- 新增 `tests/manual/test_search_inlib_ui.js`：已入库卡片带 `inlib` 类与「已入库」徽章、按钮为「重新下载」；
  未入库卡片无该类、按钮为「下载」；`.result.inlib` 规则含绿色边框与左侧高亮条。
- `run_all.py` 45 个文件全通过；11 个前端 UI 测试全通过；`node --check` 与 `check_html.py` 无错误。

## [2.0.4] - 2026-11-29

### Summary

界面架构合并：顶栏从 7 个页签收缩到 5 个——「定时」并入「下载」页，「VPN」并入「代理」页。
功能、接口和快捷键全部不变，只是把同一条链路上的东西放进同一个页面：下载和调度都在「下载」，
代理设置和 VPN 内核都在「代理」。

### Changed

- 顶栏页签：搜索 / 库 / 下载 / 代理 / 设置（原 搜索 / 库 / 下载 / 定时 / VPN / 代理 / 设置）。
- 「下载」页在原有新建下载、当前任务、下载队列之后，追加分隔条与整块「安全定时任务」（含五档节奏、
  流量预算、任务列表）；打开下载页会同时刷新队列与调度。
- 「代理」页改为「当前网络」在上、VPN 分区在下：mihomo 内核、订阅、节点、接管 JMComic 四张卡片
  原样搬入，分隔条标注「VPN（mihomo）」。
- `switchTab()` 支持旧页签名：`schedule` 自动落到「下载」，`vpn` 自动落到「代理」，
  旧书签或脚本调用不会白屏。
- 页签轮询条件从 `#tab-schedule` / `#tab-vpn` 改为 `#tab-download` / `#tab-proxy`。
- 样式新增 `.panel-divider`（虚线上边框 + 标题 + 灰色说明），用于页内分区。

### Tests

- 新增 `tests/manual/test_tabs_ui.js`：页签与面板一一对应、只剩 5 个、定时卡片位于下载页内、
  VPN 卡片位于代理页内且排在「当前网络」之后、旧面板 id 已清除、`switchTab('vpn')` / `switchTab('schedule')`
  按别名激活正确面板并触发对应刷新。
- `run_all.py` 45 个文件全通过；10 个前端 UI 测试全通过；`node --check` 通过；
  `check_html.py` 227 个 id、5 个 section、无重复无错误。

## [2.0.3] - 2026-11-29

### Summary

本地库每个本子都有「详情」按钮：打开后能看到作者与全部 TAG，点作者或任意 TAG 会直接跳到搜索页，
按「作者 / 标签」维度搜同类作品。老本子本地没记作者或 TAG 时，打开详情会按车号联网补全一次。

### Added

- 库卡片（封面网格与列表两种布局）新增「详情」按钮，与阅读 / 打开 / 导出并列。
- 详情弹窗：作者（可点）、TAG 徽章（可点）、目录、车号、张数（含缺页提示）、大小、日期，
  以及阅读 / 打开目录 / 联网补全 / 关闭四个操作。
- `jumpSearch(type, value)`：切换搜索维度（`tag` / `author`）、回填关键词、切页并立即搜索。
- TAG 徽章改为 `button.tag-chip`（hover 提亮），作者为虚线强调文字，样式在 `style.css` 的 `.modal` 段。

### Changed

- 库卡片悬浮操作改为可换行（`flex-wrap`），四个按钮在窄卡片上分两行显示，不会溢出。
- 详情弹窗里点 TAG / 作者会先关闭弹窗再跳转，避免搜索页被遮住。

### Tests

- 新增 `tests/manual/test_library_detail_ui.js` 8 组断言：作者 / TAG 按钮渲染、无作者与无 TAG 的回退文案、
  标题与作者转义、点 TAG 跳标签维度、点作者跳作者维度、空关键词不触发、`showLibraryDetail` 打开弹窗、
  找不到条目时不清空当前弹窗。
- `run_all.py` 45 个文件全通过；9 个前端 UI 测试全通过；`node --check` 与 `check_html.py`（229 个 id）无错误。

## [2.0.2] - 2026-11-29

### Summary

设置页新增「内核库（jmcomic）」卡片：一键检查 PyPI 上有没有新版本，并可在界面里直接更新
（覆盖 `src/jmcomic`、自动备份、重启生效）。检查与更新走的是和命令行脚本同一套代码。

### Added

- `hud/core_update.py`：纯标准库的检查/更新模块，HUD 与 `tools/update-jmcomic.py` 共用。
  自动探测本机 `127.0.0.1:7890` 代理，失败再退回直连；覆盖前备份到 `.hud/backup/jmcomic-<版本>-<时间>/`。
- `HudApp.core_info(force=False)`：10 分钟缓存；`HudApp.core_update_async()`：后台线程更新，
  push `core` 事件（`action=progress / update`），下载队列非空时拒绝更新。
- 路由：`GET /api/core`（读缓存）、`GET /api/core?force=1`、`POST /api/core/check`、`POST /api/core/update`。
- 界面：设置 →「本地库与系统」→「内核库（jmcomic）」卡片，显示内置版本 / PyPI 最新 / 检查时间，
  「检查更新」与「更新到 x.y.z」按钮，进度与结果写在卡片提示里。
- `tools/update-jmcomic.py` 改为调用同一模块，新增 `--force`。

### Tests

- 新增 `tests/manual/test_core_update.py` 15 项：版本号比较、本地版本读取、检查结果（有新版/同版/查询失败）、
  代理优先级（显式 / 环境变量 / 自动探测）、覆盖流程（替换、清旧文件、备份、同版本 no-op、`force` 重装、
  下载失败回滚、进度回调）。
- `run_all.py` 45 个文件全通过；`node --check` 与 `check_html.py`（229 个 id）无错误。

## [2.0.1] - 2026-11-29

### Summary

内置 jmcomic 内核库的更新方式：仓库历史压成单根提交后不能再 `git merge` 上游，
改为从 PyPI 拉最新发布版 wheel、覆盖 `src/jmcomic`，并自动备份、可选代理。
本次没有改动 HUD 运行逻辑。

### Added

- `tools/update-jmcomic.py`：检查 PyPI 最新版本（默认只读），`--apply` 时下载 wheel、
  备份 `src/jmcomic` 到 `.hud/backup/jmcomic-<版本>-<时间>/`、解包覆盖，支持
  `--version` 指定版本、`--proxy` / `JM_UPDATE_PROXY` 走代理，覆盖后刷新 git 索引。
- `更新内核库.cmd`：双击运行「检查 → 覆盖 → 冒烟验证」，适合不想敲命令的场景。
- `部署说明.md` 第三十三节：为什么用覆盖而不是 merge、更新/回滚步骤、更新后必须验证的三项。

### Tests

- 本次只新增运维脚本，HUD 代码未变；`tests\manual\run_all.py` 44 个文件全通过，
  更新脚本自身用 `--apply --version 2.7.12` 跑过一次（覆盖后与仓库内容一致）。

## [2.0.0] - 2026-11-29

### Summary

HUD 2.0：把这一轮散在 1.9.x 里的工作合并成正式版本——VPN 模块（五档节奏与规则联动、
订阅自动更新与回滚、Cloudflare 指纹协商、诊断体检、节点记忆与一键最快、wintun 一键就绪、
崩溃自愈、退出后自动恢复）、下载进度修复与一键修复缺页、网络状态四态显示、
搜索「已入库 / 重新下载」。1.9.x 的条目保留在下面作为逐次记录。

### Added

- `HudApp._library_album_ids()`：顶层目录名 → 车号映射，60 秒缓存，下载完成后自动失效。
- `HudApp._annotate_library()` / `_annotate_library_album()`：给搜索/排行/详情结果补
  `in_library`、`library_rel` 字段（复制条目，不污染记忆缓存）。
- `search_local()` 的条目本身就是「已入库」，同步带上 `in_library=True` 与 `library_rel`。
- 前端 `.badge.inlib` 样式；结果卡片与详情弹窗按 `in_library` 切换「下载 / 重新下载」。

### VPN

- 退出 HUD 时若 mihomo 正在运行，记下 `resume_pending`；下次启动 2 秒后自动恢复内核与系统代理，
  避免「刚进界面是系统直连、下载绕开 VPN」；用户主动点停止不会触发自动恢复。
- `status()` 暴露 `resume_on_start` / `resume_pending`；启动恢复成功后推 `vpn` 事件 `action=resumed`。

### Changed

- 搜索结果副标题里的徽标放在车号之后、正文之前，避免被 `text-overflow` 截断。
- 拿不到本地库路径（例如没加载 `option.yml` 的测试环境）时只记 debug 日志，不影响搜索。

### Tests

- 新增 `tests/manual/test_search_library.py` 7 项：目录→车号映射、缓存与强制刷新、路径缺失、
  条目/详情标注、原始条目不被写入、非 dict 条目原样。
- 新增 `tests/manual/test_vpn_resume.py` 7 项：`pending_resume()` 的各种不满足条件、开关关闭、
  运行中不恢复、`clear_resume()` 落盘、主动停止清标记、`_vpn_resume_async()` 起线程并在完成后清标记。

## [1.9.3] - 2026-11-29

### Summary

下载页新增「一键修复缺页」：按车号并行查详情、比对页数与本地图片数，把缺页的本子按缺口降序排进修复队列；
同时多选下载/修复不再截断，超过单任务 5 本的按「平均分」拆成多个任务。

### Added

- `HudApp.start_repair_scan(auto_queue=True)` / `cancel_repair_scan()` / `repair_scan_status()`：全库扫描比对，
  4 路并发详情请求、可随时停止、进度按 0.4 秒节流推送 `repair_scan` 事件。
- 记忆库里已记官网页数、且本地张数已经够的本子直接算「齐全」，不再发详情请求（几百本库里只有真可疑的才联网）。
- 下载页「一键修复缺页」「停止比对」按钮与进度文案（`#btnRepairScan`、`#btnRepairScanStop`、`#repairScanMeta`）。
- `split_evenly(items, limit)`：`parts = ceil(n/limit)`、前 `n % parts` 份各多 1（12 本 → 4/4/4），
  杜绝 5+5+2 这种按上限切法；`page_gap(local, remote)` 统一缺口计算。
- `hud/repair.py` 的 `MAX_SUBMIT = 200`：修复一次最多 200 本（原先 5 本）。

### Changed

- `start_download()` / `start_repair()` 改为按 `MAX_TASK_IDS = 5` 平均拆任务，返回 `tasks` 与 `count`；
  `/api/download`、`/api/library/repair` 同步带上这两个字段（`task`/`position` 保留）。
- `parse_ids()` 单次上限从 5 提到 `MAX_SUBMIT_IDS = 200`，号段同限制，错误文案说明超过要拆开。
- 前端「加入队列」「修复缺失页」多选时提示「已平均拆成 N 个任务（每个最多 5 个）」。

### Tests

- 新增 `tests/manual/test_task_split.py`（34 项）：均分算法（含 12→4/4/4、不是 5/5/2）、缺口计算、200 上限、
  扫描去重与详情比对（含 `count` 字段与记忆页数快捷路径）、状态机（重复启动/未运行取消/needs 隔离）、
  真实入队拆分（12 号 3 任务、11 目录 4/4/3）。

## [1.9.2] - 2026-11-29

### Summary

修复「下载」页的进度显示：进度条长时间停在 0～1%、总数虚高（曾出现 `7 / 944` 却几乎全部下载完成）、
失败数被覆盖、排队时也显示下载时长。根因是进度计数依赖 `image.after` 日志，而 `_JmNoiseFilter`
挂在 logger 上把这批记录整条丢弃，`_JmLogHandler` 根本收不到；同时分母把「专辑总页数」和
「每章图片数」累加了两遍。

### Fixed

- `_JmNoiseFilter` 增加 `drop_images` 开关：logger 上保留 `image.*`（只做截断），逐图记录只被会话日志的
  FileHandler 丢弃；任务日志仍保留明细。
- 分母只取专辑「总页数」（整本图片数），章节只在「只下章节」的任务里按章节 id 去重兜底，不再翻倍。
- 缓存命中的图片只计一次（不再因为 `图片已存在` 额外 +1）。
- `image.failed` 计入已处理数和失败张数；`_download_worker` 不再用「失败专辑数」覆盖图片失败数，新增
  `failed_albums`。
- 新增 `DownloadTask.percent()`：有章节信息时按「已完成章节 + 当前章节图片比例」计算，进度条可在章节内部
  平滑移动、章节完成时归位，任务结束（成功/部分失败）固定 100%。
- 排队中任务的耗时显示改为「等待 Ns」（下载耗时从真正开始算），不再把排队时间伪装成下载时长；超过 1 分钟显示
  `1m05s`。
- 完成数文案改为 `第 2 / 5 章 · 图片 120 / 300（失败 3 张）`；状态行排队显示「排队中…」，部分失败时
  toast 提示具体失败张数。
- 「新建下载」提示改为「手动下载沿用 option.yml 线程设置；定时任务按节奏档位跑（默认图 2 / 章节 1）」。

### Tests

- 新增 `tests/manual/test_task_progress.py`（16 项）：总页数与章节图片数不重复累加、只下章节兜底与去重、
  缓存图只计一次、失败图计入已处理、章节进度与平滑、完成归 100%、快照字段与排队耗时、过滤器保留
  `image.*`、FileHandler 仍丢弃逐图日志、长消息截断，以及 handler 接线（`image.after` 真正推进 `done`）。
- 新增 `tests/manual/test_task_progress_ui.js`（8 个场景）：章节/图片文案、窄进度保留小数、排队文案、
  indeterminate 兜底、部分失败 toast 带失败张数、清空任务归零。
- 回归：`test_vpn*` 56、`test_sched*` 44、`test_net_mode` 15、`node --check`、`check_html`（222 ids）、
  8 个前端 UI 测试全通过。

## [1.9.1] - 2026-11-29

### Summary

修正顶栏「网络状态」显示与真实流量不一致的问题：以前只要 `option.yml` 里没有代理就显示「直连」，
即使 VPN 已经把系统代理指向 mihomo；代理端口已经挂掉时也照样显示「代理」。现在状态由
`HudApp.net_mode()` 统一计算，区分「代理 / 系统代理 / 直连」，并在代理端口无人监听时标红。

### Fixed

- **网络状态三态**：`status()` 新增 `net_mode`（`mode/label/warn/detail/proxy/system/vpn_running`）。
  `mode=proxy` 表示 JMComic 请求经 `option.yml` 的代理；`mode=system` 表示只有系统代理在生效、
  JMComic 尚未接管（下载仍直连，提示去点「接管 JMComic」）；`mode=direct` 表示完全直连。
- **死代理标红**：`_proxy_alive()` 以 0.35 秒超时探测代理端口并缓存 5 秒，端口无人监听时
  顶栏显示「代理未连通」并在 tooltip 里说明原因，不再把坏代理显示成可用。
- **占位值不再误判**：`ProxyBuilder.build_by_str("null")` 会返回 `{"http": "null"}`，旧逻辑用
  `Object.keys(effective).length` 判断，`""`/`null`/`{}`/`auto` 都会让顶栏显示「代理」。现在
  `_proxy_targets()` 先把这些占位值过滤掉，只有真正的地址才算代理。
- **`proxies: system`**：能解析出系统代理时显示「代理」并注明「跟随系统代理（option.yml:
  proxies: system）」；系统代理没开时显示「直连」并说明实际直连，不会再停留在一个假的「代理」。
- **弹窗与代理页可读化**：「网络状态」弹窗从三段 JSON 改成结论/说明/代理/系统代理/VPN 内核
  五行；代理页的 `option.yml` 与 `系统代理` 从 `JSON.stringify` 改成 `host:port` 文本或
  「未设置（直连）」「未开启」。
- **样式**：新增 `.pill.warn`（红色状态点）。

### Tests

- 新增 `tests/manual/test_net_mode.py`（15 项）：`_proxy_targets` 的字符串/dict/JSON/空值/
  占位值、`_proxy_addr` 的 `http://`/裸地址/带认证/`[::1]`/别名，以及 `net_mode()` 的代理存活、
  代理已死、VPN 运行中备注、直连、系统代理未接管、系统代理已死、`proxies: system` 已解析、
  `proxies: system` 但系统代理未开、端口无法解析等分支。

## [1.9.0] - 2026-11-29

### Summary

定时任务从「固定并发 3/2」升级为「五档节奏 + 跟随 VPN 规则 + 流量守门」：用户按风险偏好选
大运/轿车/飞机/火箭/闪电，走代理自动降 1.5 档，命中风控特征再自动降一档；每日本地流量预算
用完即停批。同时修正了机场订阅的兼容性——面板按 UA 返回的「Base64 节点列表」会自动改用
`?flag=clash` 与 Clash 客户端 UA 重新协商，半截 YAML（面板发完不发 EOF）也能被识别并重试。

### Added

- **下载节奏五档**：🚚 大运 / 🚗 轿车（默认）/ ✈️ 飞机 / 🚀 火箭 / ⚡ 闪电，逐档放大并发与
  每日额度、缩短章节间隔；档位之间用小数插值（`profile_at`），因此「降 1.5 档」这类粒度可落地。
- **VPN 规则联动**：`VpnManager.route_for(host)` + `match_rule_target()` 解析订阅 rules，判断当前
  API 域名是走代理、直连还是被 REJECT；走代理自动降 1.5 档（最低到大运），`REJECT` 直接拦下
  本批。面板「实际生效」一行会写明命中哪条规则、走了哪条出口。
- **风控自动降档**：任务失败且命中 403/429/451、封禁/风控/访问频繁等特征时 `penalty +1`，
  成功一次再 `-0.5`（0–5 档），避免连续撞墙。
- **流量守门**：`flow_budget_gb`（0–2048，0 = 不限，默认 50）按实际下载字节累计，超预算立即
  取消本批；`after_image` 插件顺带做每图随机停顿（图片级节奏），并计入当日用量。
- **随机抖动**：本间间隔在档位区间内随机，每 N 本插入一次 2–10 分钟长停顿，避免固定节奏。
- **每日本数是软阈值**：五档的每日软额度放宽到 大运 10 / 轿车 20 / 飞机 30 / 火箭 50 / 闪电 100 本，
  批次 2/3/5/8/12；超过本数额度不再硬停，而是再降 0.5 档、每批只下 1 本继续慢跑（每日批次仍是
  硬上限）。想更保守就把档位往前调，而不是被额度卡死。
- **闪电档免责确认**：选择 ⚡ 需在弹窗勾选「我了解风险」才会提交（纯提醒，不构成担保）。
- **订阅协商**：`SUB_ALT_UA`（clash-verge）、`_with_flag_clash()`、`_negotiate_clash()`、
  `_node_list_scheme()`、`_subscription_complete()`；支持「允许半截内容 + 完整性校验」，
  针对面板发完不发 EOF 的情况。

### Changed

- `fetch_subscription` 改为 `allow_partial=True` + `early_probe`：先少量字节判断是不是节点列表，
  是就立刻改走 `flag=clash` 协商，不再空等 40 秒超时。
- 定时任务面板：`#schedulePolicy`、`#scheduleStats` 改用实际生效 profile；新增档位选择器、
  实际节奏/VPN 路由说明、流量预算输入与进度条。
- `hud/__init__.py` 版本号升到 1.9.0。

### Tests

- 新增 `tests/manual/test_sched_vpn.py`（44 项）：规则匹配（DOMAIN/SUFFIX/KEYWORD/REGEX、
  IP-CIDR→UNKNOWN、direct/global）、档位插值与降档、流量计量、风控识别、`set_tier`/
  `set_flow_budget` 校验、REJECT 拦截与路由缓存、status 形状、`_finish` 惩罚升降、
  本数软额度不拦截批次/批次硬上限仍拦截/额度边界。
- `test_vpn*.py` 56 项、`test_sched_vpn.py` 44 项全部通过；`node --check` 与 HTML 结构检查通过。

## [1.8.0] - 2026-11-29

### Summary

VPN 面板从「能连上」升级到「能自己解释为什么连不上、能自动维护订阅」：新增一键网络体检
（直连/代理出口 IP 对比）、节点搜索排序与一键切最快、粘贴订阅内容兜底 Cloudflare、订阅
自动更新与 3 份备份回滚、TUN 缺 wintun.dll 时自动补齐、开机自启、崩溃自动重启、内核日志抽屉。

### Added

- **网络体检**：`VpnManager.diagnose()` 逐项检查内核文件/进程、控制台 API、系统代理、订阅、
  当前节点，并分别经直连与 `127.0.0.1:port` 取 `cdn-cgi/trace` 出口 IP 对比；出口 IP 相同即
  提示「流量可能没走代理（规则直连或 Mode=direct）」。面板「诊断」按钮展示逐项结果与可复制报告
  （`GET /api/vpn/diagnose`）。
- **节点体验**：节点列表支持搜索与按延迟/名称排序（前端本地过滤，不重复请求）；切换节点会被
  记住（`last_selection`），内核重启/自动重启后自动恢复；「测速并选最快」一次拉全部策略组延迟
  并切到每组最快节点（`POST /api/vpn/best`）。
- **Cloudflare 兜底**：订阅下载按 `chrome → safari17_0 → edge101` 轮换指纹重试；全部被验证页
  挡住时提示改用「粘贴订阅内容」（`source` 直接接受多行 YAML / 单行 Base64，面板新增 textarea）。
- **订阅自动更新**：`sub_auto_update_hours`（0=关闭，默认 24，上限 168），后台每 120 秒最多检查
  一次，到期自动重新下载；失败保留旧订阅并只记警告。订阅新鲜度 `age_hours`/`stale` 与「订阅已
  N 未更新」徽标。
- **备份与回滚**：每次更新订阅前把旧文件轮转为 `subscription.yaml.bak.1..3`，面板列出时间/大小，
  一键回滚（`GET /api/vpn/backup`、`POST /api/vpn/restore`）。
- **TUN 一键就绪**：缺 `bin\wintun.dll` 时自动从 wintun.net / GitHub 下载 zip 并提取 amd64 版；
  非管理员会明确提示需要以管理员身份运行（`POST /api/vpn/wintun`、`tun_support.can_install`）。
- **开机自启**：`%APPDATA%\...\Startup\JMComicHUD.cmd` 写入/删除，「接管 JMComic」卡片勾选框。
- **崩溃自愈**：内核意外退出后 3 秒自动重启（策略取当前设置），5 分钟内最多 2 次，超出则停止并
  提示；`auto_restart` 可在设置中关闭。
- **内核日志抽屉**：面板直接看 `mihomo.log` 末尾 200 行与文件路径（`GET /api/vpn/log`）。

### Changed

- `status()` 增加 `auto_restart`、`autostart`、`last_selection`；`subscription` 增加
  `age_hours`、`auto_update_hours`、`stale`、`backups`；`tun_support` 增加 `can_install`。
- 订阅保存会记录 `sub_updated_ts`，作为自动更新与新鲜度判断的时间基准。
- `set_subscription` 支持 `paste` 来源，名称记为「粘贴的订阅」。

### Tests

- 新增 `tests/manual/test_vpn_ops.py`（24 项）：备份轮转/回滚、粘贴识别、设置校验、自动更新判定、
  开机自启写入、wintun 提取优先级、诊断结论（用 stub 管理器覆盖健康/出口相同/未运行三种情况）。
- `tests/manual/test_vpn.py` 适配指纹轮换（验证页会重试 3 次）。
- 合计 56 项单元测试通过；前端 `node --check`、`tests/manual/check_html.py`、7 个既有 UI 测试通过。

## [1.7.1] - 2026-11-29

### Summary

修好「填了订阅链接却拉不下来」：订阅下载改为流式 + 低速判定 + 3 次重试，慢速机场不再被
30 秒总超时掐死；失败时给出能照做的中文原因（Cloudflare 人机验证、链接过期、返回 HTML 等），
下载进度实时显示在 VPN 面板。

### Fixed

- 订阅下载用 `http_get`（curl_cffi `stream=False`）时 `timeout` 是**总传输时限**：
  `dasho.pqjc.site` 这类被 Cloudflare 挡住的慢线路在 30 秒后被 `curl: (28)` 硬切断，
  `subscription.yaml` 从未落盘，UI 里自然没有节点。
- curl (28) 现在翻译成「N 秒内没收到新数据（已接收 X）」，Cloudflare 拦截、
  HTTP 401/403/404、200 返回 HTML、空响应各自给出可操作提示。

### Changed

- 新增 `http_get_streamed()`（`stream=True` + 低速窗口 10+30 秒 + 总兜底 300 秒 + 32 MB 上限
  + 进度回调）与 `fetch_subscription()`（最多 3 次、退避 2/5 秒；5xx/429/空响应重试，
  人机验证页不重试）。
- `set_subscription()` 下载期间不再长时间持有 `_op_lock`，只设 busy + 进度，落盘仍在锁内；
  内核正在运行时提示「重启 VPN 后生效」。
- `prefetch_providers()` 也改用流式下载（45 秒兜底），避免 provider 拖住启动。
- 前端 VPN 面板轮询时显示下载进度/重试文案（原来只显示 `last_error`）。

### Tests

- `tests/manual/test_vpn.py` 新增 `LocalPanelTests`：本地 `ThreadingHTTPServer` 模拟慢速滴流
  （640 B/s）、503 重试、Cloudflare 验证页、HTML、空响应共 7 项；全套 32 项 OK。

## [1.7.0] - 2026-11-29

### Summary

本地库支持「修复缺失页」：勾选缺页的本子，一键把没下完的页面补回来；只补缺的、不动已有的，
存进库里真实目录（单章节不再多套一层）。

### Added

- `hud/repair.py`：`parse_rels()`（≤5 本、拒绝路径穿越）、`existing_variant()`（同名主干任意后缀即算已下载）、
  `image_target()`（把规则路径重定基到真实库目录）、`plan()`（只列缺页）、`download_missing()`（并发补页、可取消、带进度）。
- `hud/library.py`：条目新增 `expect`（官网页数）与 `missing`（缺页数）；`build_items()` 从记忆库 `pages` 推算。
- `hud/core.py`：`start_repair()`、`_repair_option()`、`_repair_worker()`；`DownloadTask` 增 `kind`/`rels`，
  修复任务与下载共用队列、顺序执行。
- `hud/server.py`：`POST /api/library/repair`。
- 前端：库页「修复缺失页（N）」按钮、卡片橙色「缺 N 页」角标、队列里显示「修复 N 本」。

### Changed

- 修复任务图片并发固定 2，任务间仍保留 3 秒间隔；一次最多 5 本（与手动下载同一准则）。

### Fixed

- 下到一半的本子以前只能整本重下；现在按官网页数逐页比对，只补缺失页。
- 本地是 `.webp`、目标名是 `.jpg` 的情况不再重复下载。
- 本子详情接口只回章节列表、不带每章图片（`page_arr` 为 `None`）时，修复任务按章节补取详情，不再空转或报 `len(None)`。
- jmcomic 的长重试日志（含 UA/headers）现在在 logger 层统一截断，任务日志里也不再整段刷屏。

### Tests

- 新增 `tests/manual/test_repair.py`（22 项断言）、`test_library_index.py` 增 `expect`/`missing` 断言、
  `test_download_queue.py` 增 `/api/library/repair` 路由用例。
- 全量 44/44 通过（37 py + 7 node）。

## [1.6.0] - 2026-11-29

### Summary

按运行日志重新标定网络参数：图片读超时不再被 15 秒掐断，图床探测不再把「慢但活着」的线路判死，
失败的图床会冷却并被跳过，重试之间有了退避。

### Added

- `hud/net.py`：`DomainHealth`（图床健康度，连续 2 次失败冷却 10 分钟、成功即清零）、`_patch_domain_choice()`（跳过冷却域名 + 重试退避）、`_backoff_seconds()`。
- `hud/network.py`：`_seed_health()`——本次测速就超时的图床直接进入冷却。

### Changed

- 图片请求读超时 15 秒 → `MEDIA_TIMEOUT = 30.0`（仅 `/media/` URL，接口请求仍是 15 秒）。
- 图床探测超时 8 秒 → 20 秒，探测并发 3 → 4。
- 封面预览客户端超时 8 秒 → 5 秒、重试 1 次（最坏 10 秒，原来 16 秒以上）。

### Fixed

- 150 次超时里 114 次是 15 秒读超时：慢图床被过早放弃，单张图最慢 86 秒、图片阶段 148 秒。
- 8 秒探测超时把 8 个图床里的 6 个判死，实际可用线路被人为压到 2 条。
- 重试背靠背打同一批域名，限流时会连续撞墙。

### Tests

- `tests/manual/test_net.py` 增加图片超时、图床冷却、冷却跳过、退避四组断言（14 个 OK 行）。
- 全量 43/43 通过（36 py + 7 node）。

## [1.5.2] - 2026-11-29

### Summary

修复 `logs\` 日志输出异常：同一条 jmcomic 记录在会话日志里会出现两遍（jmcomic 原始格式
`[时间] [线程]:【topic】` 与 HUD 格式各一行），重试日志单条能到 1KB；另外每次短命进程
（测试、`python -c "import hud.core"`）都会在 `logs\` 留一个 0 字节文件。

### Fixed

- `hud\app.py`：无控制台时 `sys.stdout` 改为指向 `os.devnull`（原来指向会话日志，正好让
  jmcomic 默认的 `StreamHandler(sys.stdout)` 把原始格式再写一遍）；`sys.stderr` 仍写会话日志，
  崩溃堆栈不丢。
- `hud\core.py`：`HudApp._install_log_handler()` 先摘掉 `jmcomic` logger 上除文件之外的
  `StreamHandler` 并 `propagate = False`，只保留 `_JmLogHandler` + 会话文件。
- `hud\core.py`：`_JmNoiseFilter` 增加 `MAX_MESSAGE = 400`，jmcomic 超长记录截断为前 400 字
  并标 `…（超长已截断）`。
- `hud\logging_setup.py`：`RotatingFileHandler(..., delay=True)`，不写日志的进程不再落 0 字节文件。
- `tests\manual\run_all.py`：通过 `JM_HUD_LOG_FILE` 把测试会话日志定向到
  `logs\tests-YYYYMMDD-HHMMSS.log`，不再每个用例留一个日志文件。

### Tests

- `tests\manual\test_logging.py` 适配 `delay=True`（先断言文件尚未创建，写一条日志后再断言存在）。
- 全量 43 个用例通过（36 python + 7 node）。

## [1.5.1] - 2026-11-29

### Summary

修复下载目录多套一层的问题：单章节本子的章节名与本子名相同，`Bd / {Atitle} [JM{Aid}] / Ptitle`
会生成 `标题 [JMxxxx]/标题/`，现在单章节下载直接把图片放进本子目录（与历史下载的平铺形态一致）。
多章节本子仍保留 `第01话` 这类章节目录。

### Fixed

- `_AlbumSuffixDirRule.decide_image_save_dir()`：单章节本子折叠重复的章节层；多章节不受影响。
- 已有数据：把今天下载的 `和大肥鱼的末日生存攻略 [JM1488599]` 与
  `[临月汉化][Dearonnus] Christmas Story` 两层目录合并成一层（19 + 45 个文件）。
- 测试：新增 `tests\manual\test_download_paths.py`（单章折叠、多章保留、无异名折叠、无
  `episode_list` 兜底）；`test_download_queue.py` 的任务日志改写到临时目录，不再污染
  `logs\tasks\`；测试总数 43（36 python + 7 node）。

## [1.5.0] - 2026-11-29

### Summary

HUD 1.5.0（上游 jmcomic 仍为 2.7.12）。下载页从「单任务槽」改为「排队队列」：
可以连续加入多个任务，队列按顺序执行，每个任务之间留 3 秒间隔；排队中的任务可单独移除，
运行中的任务可请求取消，也可一键清空排队项。并发上限按《部署说明》第十一节收敛为
图片 1–8、章节 1–4，越界直接报错而不是悄悄写进 `option.yml`。

### Added

- 下载队列：`HudApp.queue`、`queue_snapshot()`、`_kick_queue()`、`_queue_pump()`，与定时任务
  共用同一个任务槽，调度器在跑时队列自动等待。
- 接口：`GET /api/download/queue`、`POST /api/download/cancel`（按 `id`）、`POST /api/download/clear`；
  `POST /api/download` 现在返回 `task` / `position` / `queue`。
- 事件总线新增 `queue` 事件；下载页新增队列卡片（`#queueCard` / `#queueList` / `#btnClearQueue`）。
- 测试：`tests\manual\test_download_queue.py`（8 组：顺序执行、排队/运行中取消、清空、
  单任务 5 个上限、并发上限、HTTP 路由）与 `test_queue_ui.js`（队列卡片渲染）；测试总数 42（35 python + 7 node）。

### Changed

- `start_download()` 改为入队并立即返回位次；`cancel_download(task_id=None)` 支持按任务取消。
- `DownloadTask` 支持 `state="queued"`：排队期间不算开始时间，日志文件按需打开，`snapshot()`
  增加 `queued_at`。
- 并发上限：`threading.image` 1–8、`threading.photo` 1–4（`save_settings` 越界报 `ValueError`）。
- 下载页按钮文案改为「加入队列」，并补充准则提示。

### Fixed

- 连续提交下载不再报「已有下载任务在运行」；每个任务之间留 3 秒间隔，避免连续请求触发风控。
- 同一秒内连续入队时任务 id 曾互相重复（只按秒取时间戳），现在改为「时间戳 + 进程内序号」，
  按 id 取消/移除不会再误伤别的任务。

## [1.4.0] - 2026-11-29

### Summary

HUD 1.4.0（上游 jmcomic 仍为 2.7.12）。本次修复「签到失败」误报：移动端签到接口在成功或
重复签到时都返回 `{"code":200,"data":[]}`，jmcomic 把空数组当 base64 解码会抛
`TypeError: ... not 'list'`，HUD 以前据此报失败，实际当天早已签上。现在由 HUD 自己判读响应，
并用网页端 `/ajax/user_daily_event` 的 `dateArray` 做权威核对，核对不到就网页补签、仍无法
核实时如实显示「未核对」。同时把只存在内存 / 浏览器 localStorage 的两项界面设置改为落盘。

### Added

- `hud\webcheckin.py`：网页端签到核对与兜底。自动探测可用网页镜像
  （`comic18j-kiki.com` → `18comic-mhws.cc` → …，`.hud\webcheckin.json` 缓存，`JM_HUD_HTML_DOMAINS` 可覆盖），
  `signed_today()` 读 `dateArray` 判断今天是否已签，`sign()` 走 `/ajax/user_daily_sign` 补签；
  为不拖慢启动，网页客户端重试压到 1 次、超时 6 秒。
- `hud\prefs.py`：界面偏好持久化（`.hud\prefs.json`，白名单 `log_level` / `library_cover`，
  原子写、损坏回退默认、未知键拒绝）。
- `POST /api/prefs`；`/api/settings` 返回并接受 `library_cover`、`log_level`。
- 测试：`tests\manual\test_prefs.py`，`test_checkin.py` 重写为 12 组场景，`test_checkin_core.py` 跟进新接口；
  测试总数 40（34 python + 6 node）。

### Changed

- `hud\checkin.py` 重写：不再读 `JmApiResp.res_data`，改为自己 `get_daily` 取 `daily_id` +
  `req_api(API_DAILY_CHK)`，按 `data` 是否为空分流；状态新增 `verified`（是否核对）与
  `source`（`api` / `web` / `api+web`）。空 `data` + 网页确认已签 → 「已核对」；网页确认未签 → 自动网页补签；
  移动端异常 → 网页兜底。
- 设置页「日志级别」与「库页封面」现在都写 `.hud\prefs.json`，重启与换 WebView profile 都不丢。
- `hud\core.py` 的 `CheckinManager` 接入 `WebCheckin`；`set_log_level()` 同时持久化偏好。
- 账户页签到状态旁显示「已核对 / 未核对」。

### Fixed

- 签到「失败」误报：`TypeError: argument should be a bytes-like object or ASCII string, not 'list'`
  不再当作签到失败，也不再反复重试。
- `test_import_settings.py` / `test_import_route.py` 的 FakeApp / Fake 跟随 `save_settings` 新参数。

## [1.3.0] - 2026-11-29

### Summary

HUD 1.3.0（HUD 独立版本号；上游 jmcomic 仍为 2.7.12）。本次更新优化网络传输层：
同一线程内复用 TCP/TLS 连接、连接与读取超时拆分、关闭启动期域名服务器同步等待、
缓存过期后后台自动重测线路、本地页面 ETag/304 与图片长缓存。

### Added

- `hud\net.py`：`KeepAlivePostman`（每线程一个 `curl_cffi.Session`，cookies 同步到所有活会话，
  出错丢弃会话交给 jmcomic 重试）、`wrap_client()`（幂等包装，失败保留原客户端）、
  `tune_postman()`（单值 timeout → `(6.0, 15.0)`）、`own_domains()`（关掉建客户端时的域名服务器同步）。
- 启动后台测速：缓存超过 6 小时或没有可用线路时，启动 25 秒后自动跑一次（`JM_HUD_AUTO_NETWORK=0` 可关）。
- 线路黏性排序 `_sticky_order()`：新首选线路要比当前线路快 20%（图床 25%）以上才切换。
- 新增测试 `tests\manual\test_net.py`，测试总数 39。

### Changed

- `hud\core.py` 四个建客户端点统一走 `net_ext.wrap_client()`。
- 测速并发：API 4 → 6，图床 2 → 3（仍只在缓存过期时跑一次，避免触发限流）。
- 静态资源：`index.html`/`app.js`/`style.css` 发 `ETag` + `Cache-Control: no-cache`，支持 `If-None-Match` → 304；
  `/api/thumb`、`/api/cover` 改为 `public, max-age=86400`；API 仍是 `no-store`。
- `部署说明.md` 重写「十九、网络线路优化」，新增「二十七、网络传输层优化（1.3.0）」。

### Fixed

- 关闭 HUD 时 WebView2 提前断开连接不再打印 `ConnectionResetError` 堆栈。
- 建客户端时同步等待 TOS 域名服务器（每个最多 15 秒）导致的启动卡顿。
- 自动签到：JM 接口返回 `{"code":200,"data":[]}` 时上游 jmcomic 会在 base64 解码处抛 `TypeError`，
  HUD 改为按「今天已签到」处理，不再当网络错误反复重试。

## [1.2.0] - 2026-11-29

### Summary

HUD 1.2.0（HUD 独立版本号；上游 jmcomic 仍为 2.7.12）。本次更新给本地库加上分类系统：
时间 / 车牌号 / 标题 / 大小 / 页数排序，TAG 分类面板与多选筛选，搜索栏 TAG 快捷入口与补全；
内置 340 个站内常用 TAG 词表，并可用后台任务补全旧本子的元数据。

### Added

- 本地库分类系统：按分类（类型 / 属性 / 服装 / 行为 / 场景 / 作品 / 版本·状态 / 活动）展示 TAG，
  可多选并按 AND 过滤，每个 TAG 带命中数量。
- 本地库排序：时间（发布日期，缺失时回落到目录修改时间）、车牌号（JM 号）、标题、大小、页数，支持升降序。
- 本地库筛选框：同时匹配目录名、标题、作者、车号、TAG。
- 卡片信息：显示 JM 车号、发布日期与前 3 个 TAG（行模式前 6 个），点 TAG 直接筛选。
- 搜索栏 TAG 支持：搜索页新增热门 TAG 快捷 chips 与 TAG 补全（datalist）；「本地」搜索命中 TAG。
- `hud\tags.py`：340 个站内常用 TAG 的内置词表，含分类、别名归一（无码→無修正等）、
  简繁/全半角归一与前缀建议。
- `hud\library.py`：本地库索引（车号解析、记忆库元数据合并、排序、过滤、分类计数）。
- 后台补 TAG：`POST /api/library/enrich`，3 并发补全旧本子的作者 / TAG / 发布日期，
  进度以 `library_enrich` 事件推送；首次进入库页发现未补全会自动跑一次。
- 新增测试 `tests\manual\test_tags.py`、`tests\manual\test_library_index.py`、
  `tests\manual\test_tags_ui.js`，测试总数 38。

### Changed

- `/api/library` 支持 `sort` / `order` / `tag` / `q` 参数；新增 `GET /api/tags`。
- 本地搜索结果显示标题、车号、发布日期与 TAG，并可按上述字段命中。
- `部署说明.md` 新增「二十六、TAG 分类与本地库排序」。

### Fixed

- 日志目录不可写时，HUD 启动不再因 `RotatingFileHandler` 抛异常而崩溃，降级为仅控制台输出。
- 会话日志裁剪在重复初始化时仍会执行（此前只在首次创建 handler 时裁剪）。
- 客户端提前断开（WebView2 复用连接时常见）不再在日志里打印整段 `ConnectionResetError` 堆栈。

## [1.1.0] - 2026-11-28

### Summary

HUD 1.1.0（HUD 独立版本号；上游 jmcomic 仍为 2.7.12）。本次更新集中完善网络线路、
导入与本地库、记忆缓存、设置页和日志系统，并补上导入/下载目录的车号命名。

### Added

- 网络线路自动测速：解析 JM 分流文件，测 API 线路和图床延迟，重排域名并缓存 24 小时。
- 网络线路手动选择：可固定 API 线路和图床，也可恢复自动测速结果。
- 登录成功后自动签到：默认开启，同一天同一账号不重复请求，失败不影响登录；支持立即签到。
- 导入递归扫描整棵目录树，自动识别多级本子目录；导入数量上限可在设置中调整（0 表示不限制）。
- 导入分析进度显示，4 个并发查询，连续 4 个网络失败或 120 秒后自动中止剩余查询。
- 导入时检测已入库本子，分析完成后可选择“跳过已入库”或“仍然导入”。
- 导入失败的车号、原因和时间记录到 `memory\failures.json`，成功导入后自动清除。
- 记忆文件夹：缓存搜索页、本子详情、封面、导入记录和失败记录，可在设置中开关和清空。
- 记忆缓存上限可调：车号记录、搜索页、封面、失败记录四类上限独立设置，超限自动裁剪最旧数据。
- 记忆后台校验（P0+P1）：详情 7 天新鲜/30 天硬过期，搜索页 15 分钟新鲜/6 小时硬过期；
  命中旧缓存先返回，再后台刷新；404 自动删除记忆；支持搜索“强制联网”和详情“刷新详情”。
- 本地库首次进入增加免责声明和 18 岁确认，需等待 5 秒后才能查看内容。
- 本地库支持封面网格/行列表切换，关闭封面时按搜索结果样式排列。
- 本地库支持“补车号”：按导入记录、详情记忆和旧导入日志匹配，给旧目录追加 ` [JM<id>]`。
- 设置页按账号、搜索与缓存、网络与下载、本地库与系统四个模块分组，并记住上次模块。
- 日志独立到项目根 `logs\`，每次启动生成 `hud-YYYYMMDD-HHMMSS-<pid>.log`，任务日志在 `logs\tasks\`。
- 本地离线搜索翻译：OPUS-MT + CTranslate2，默认关闭，可在设置中开启。
- 搜索封面预览开关：默认关闭；开启后独立的封面客户端只取小图。
- 导入和下载的本子目录末尾自动追加 ` [JM<id>]`，默认开启，可在设置中关闭。

### Changed

- 封面预览默认关闭；封面请求使用独立客户端（`retry_times=1`、`timeout=8`），不再跟随主客户端 5 次重试。
- `option.yml` 的请求超时从默认 30 秒调整为 15 秒，减少弱网等待；重试次数仍为 5。
- 下载任务仅在本次任务内替换目录规则为 `Bd / {Atitle} [JM{Aid}] / Ptitle`，不修改用户的 `option.yml`。
- 记忆缓存从“到期直接过期”改为“先显示旧数据、后台校验”，网络失败时继续使用旧缓存。
- 日志不再写入 `.hud\logs\`，统一迁移到项目根 `logs\`；旧日志文件保留可查。
- 设置页从平铺卡片改为四模块导航；各模块只刷新自己需要的状态。
- 导入分析从逐个串行查询改为 4 并发，并复用 30 天内的详情记忆。
- 书库旧目录补车号只做本地匹配，不批量联网，也不猜测无法识别的车号。

### Fixed

- 修复封面预览在弱网下被主客户端多域名重试拖到 60–120 秒的问题。
- 修复重复下载任务、VPN 未订阅等业务错误被记录为 HTTP 500 的问题。
- 修复 favicon 反复 404 的日志噪音。
- 修复导入分析重复点击会并发启动多次、进度互相覆盖的问题。
- 修复弱网下导入分析长时间卡住、无法提前结束的问题。
- 修复记忆缓存过期后仍长期显示旧标题/标签/封面，以及本子下架后仍能打开的问题。
- 修复旧导入目录没有车号、库中难以对应车号的问题。
- 修复设置页部分状态在切换标签后不刷新的问题。

### Removed

- 移除导入候选固定 20 个的上限，改由设置中的导入上限控制。
- 移除对 `.hud\logs\` 的新日志写入（历史文件不删除）。

## [2.7.12] - 2026-11-11

### Summary

本次更新优化域名重试机制，优先使用成功率高的域名，包括图片请求。统一导出插件的的命名、加密和安全清理，减少歧义。命令行功能丰富。

### Added

- 图片下载失败时自动切换图床重试，移动端模式可自动更新可用图床。
- `jmv` 支持一次查询多个车号、直接传入本子网址，以及用 `--json` 输出详情。
- PDF 导出支持随机密码加密，用法与 ZIP 一致。
- 支持通过 `python -m jmcomic` 启动命令行下载。

### Changed

- 下载自动优先尝试失败较少的域名，重试次数统一由 `retry_times` 控制，无需再配置 `advanced_retry` 插件。
- ZIP、PDF 和长图默认以“[JM车号]标题”命名，整本导出使用本子信息，按章导出使用章节信息。
- 加密配置有误或缺少依赖时，会在导出前明确提示，避免生成未加密文件。

### Fixed

- 优化系统代理兼容性。
- 修复按章压缩时误删其他章节图片、覆盖文件的问题。
- 修复图片转换格式后 PDF、长图漏页，以及导出后的原图清理问题。
- 修复下载失败时命令行仍报告成功，以及复制配置后互相影响的问题。

### Removed

- 网页域名自定义统一使用 `DOMAIN_HTML_LIST = [域名]`，移除 `DOMAIN_HTML`；不配置时自动获取可用域名。
- 移除旧域名查询方法 `get_html_domain_all_via_github`，请改用 `get_html_domain_all`。

## [2.7.11] - 2026-11-04

### Summary

本次更新新增异步网页端客户端 `AsyncJmHtmlClient`、顶层 `auth` 登录配置与插件异步执行接口，移除外部 `commonX` 依赖，并修复 `SessionPostman` 会话状态与网页端搜索总数解析问题。

### Added

- 新增异步网页端客户端 `AsyncJmHtmlClient`（`async_html`），支持本子/章节详情、搜索、分类排行、收藏夹、评论、每日签到及可用网页域名自动获取。
- 新增顶层 `auth` 登录配置（支持 `username`、`password`、`cookies` 及 `${ENV}` 环境变量占位符）与 `option.login_with_option_auth()` / `login_with_option_auth_async()` 登录接口，配套新增 [登录指南](https://jmcomic.readthedocs.io/zh-cn/latest/tutorial/17_login/)。
- `AsyncJmcomicClient` 新增 `download_album_cover` 异步封面下载；`JmOptionPlugin` 新增 `async_invoke`（配合 `JmOption.call_all_plugin_async`），支持插件异步执行与同步插件自动线程卸载。

### Changed

- 移除外部 `commonX` 包依赖，核心工具与 `Postman` 实现内聚至 `jmcomic.common`。
- 未显式配置 `client.async_impl` 时，异步客户端默认跟随 `client.impl`（`html` 对应 `async_html`，其余对应 `async_api`）。
- 顶层下载、`favorite_folder_export` 插件及 GitHub Actions 配置统一改用 `auth` 自动登录；直接调用 `client.login()` 仅作用于当前客户端实例，不再修改全局 `option`。

### Fixed

- 修复 `SessionPostman`（`curl_cffi_session`、`requests-session`）更新 `cookies` 时覆盖已有会话 Cookie、`copy()` 报错及 `requests-session` 未自动注入默认请求头的问题。
- 修复网页端搜索结果总数显示 `1000+` 时正则解析失败的问题。

## [2.7.10] - 2026-10-22

### Summary

本次更新支持 API 客户端在 `get_album_detail` 传入章节 ID 时自动重定向至父本子，新增收藏状态不匹配时的自动回滚保护，提取每日签到判重关键字为可配置类字段并补齐简体文案，优化免分割图片下载判断，并同步禁漫 APP `2.1.12` 版本号与内置 API 域名。

### Added

- `JmAlbumDetail` 新增 `series_id` 字段；同步与异步 API 客户端的 `get_album_detail` 新增 `allow_redirect: bool = True` 参数，当传入多章本子的子章节 ID 时默认打印 `api.album_redirect` 提示日志并自动重定向获取所属父本子详情。
- `JmUserClient` 与 `AsyncJmcomicClient` 新增 `DAILY_ALREADY_CHECKED_IN_KEYWORDS` 类字段，统一管理每日签到重复打卡匹配关键字，方便外部自定义扩展。
- 同步与异步 API 客户端的 `toggle_favorite_album`、`add_favorite_album`、`delete_favorite_album` 新增 `rollback_when_mismatch: bool = True` 参数，在底层 Toggle 接口返回类型与预期不符时默认自动再次请求回滚服务端状态后再抛出异常。

### Changed

- 更新禁漫移动端版本号 `JmMagicConstants.APP_VERSION` 至 `2.1.12`，并同步更新内置 API 域名列表 `JmModuleConfig.DOMAIN_API_LIST`。
- 优化 `JmOption.need_to_decode_image` 判断逻辑：当图片分割数计算结果为 `0`（无需拼接还原）时直接返回 `False`，避免无效解码开销。

### Fixed

- 修复移动端 `daily_checkin` 在服务端返回简体中文 `"今天已经签到过了"` 以及网页端返回 `{"error": "finished"}` 时未能识别为重复签到（`CODE_ALREADY_CHECKED_IN`）而误抛异常的问题。
- 修复移动端对已收藏本子调用 `add_favorite_album`（或对未收藏本子调用 `delete_favorite_album`）时，底层 Toggle 接口直接翻转服务端收藏状态且未回滚的问题。

## [2.7.9] - 2026-10-13

### Summary

本次更新支持基于 `DownloadControl` 的协作式取消下载与多层级共享 Runtime 调度，重构批量下载结果为保序检索集合，降低默认图片并发配置，并优化多任务进度界面。

### Added

- 新增 `JmTempRuntime`、`JmSyncRuntime` 与 `JmAsyncRuntime`；裸同步 Downloader 的局部调度使用临时单池 Runtime，顶层同步 API 或自定义同步调度可复用 `album/photo/image` 三层线程池，异步下载可复用 `decode` 线程池。
- 新增 `DownloadControl` 和 `DownloadCancelledException`，支持通过任务上下文协作式取消同步与异步下载；`DownloadCancelledException` 支持通过 `completed_results` 与 `unfinished_ids` 读取批量取消时的已完成成果与未完成 ID。
- `BatchResult` 重构为独立类，保持输入 FIFO 原序并支持车号检索与下标访问，不再继承 `set`。
- `DownloadResult` 新增 `album` 和 `photo` 快捷实体访问属性。
- 新增 `JTC` (Jm Task Context) 门面类，统一提供上下文、Runtime、Option 及取消控制器的快捷读取方法。
- `jmcomic --dry-run` 使用随机模拟任务预览多任务进度和重试日志，不请求网络、不下载图片、不写日志文件，也不加载 `--option` 配置；不能与 `--no-progress` 同用。

### Changed

- 默认图片层下载并发配置 `download.threading.image` 从 30 调整为 20。
- 下载调度统一使用标准库 Executor；顶层 API 和裸同步 Downloader 的临时调度显式关闭自己创建的 Runtime，`jm_task_context` 只传播字段；外部 Runtime 和 Executor 仍由调用方关闭。
- 顶层下载会把 Runtime 和 Option 作为公开字段直接放入任务上下文；Runtime 不依赖 Context 或 Option，未配置的层级由实际调用点传入默认 worker 数。

### Fixed

- 同步和异步下载器共用一个动态进度界面与日志区，已结束任务保留到最后一个活动下载器退出，再统一关闭界面。
- 界面启动或渲染失败时清理注册状态；界面退出失败时仍执行下载器资源释放，避免影响后续下载。


## [2.7.8] - 2026-10-07

### Summary

本次更新修复禁漫 API 响应携带 UTF-8 BOM 导致 JSON 解析与校验失败的问题（#585），并兼容空下载场景下的 GitHub Actions 工作流。

### Fixed

- **API 响应 UTF-8 BOM 兼容与校验统一**：在 `JmcomicText.try_parse_json_object` 中增加对 UTF-8 BOM 字符（`\ufeff`）的过滤剥离，并在同步/异步客户端中统一使用该方法进行 API 响应合法性校验，彻底解决因 BOM 导致客户端误判为非 JSON 响应并反复重试耗尽的问题（[#585](https://github.com/hect0x7/JMComic-Crawler-Python/issues/585)）。
- **下载 Actions 工作流空目录保护**：在 `download.yml` 与 `download_dispatch.yml` 中增加对 `$JM_DOWNLOAD_DIR` 是否存在及是否非空的判断；在无本子下载时跳过压缩和构件上传，避免目录不存在导致工作流异常中断。

## [2.7.7] - 2026-09-12

### Summary

本次更新新增签到及打卡日历接口，为本子详情增加收藏与点赞状态，修复 HTML 登录结果校验。引入插件依赖声明、依赖策略，并完善收藏夹导出插件的失败重试与汇总提示，新增
Calibre metadata 插件。

### Added

#### 每日签到

| 功能                          | 说明                                                                                                                                                |
|:------------------------------|:----------------------------------------------------------------------------------------------------------------------------------------------------|
| `get_daily` / `daily_checkin` | HTML/API 客户端支持获取每日签到信息与打卡日历、执行每日签到，未提供 `daily_id` 时自动获取。 |
| `JmDailyCheckinResp`          | 双端统一返回标准打卡状态（`code=0` 签到成功，`code=1` 今日重复打卡，透传服务端 `msg`），其余失败直接抛异常。                                        |

#### 实体字段

| 字段                        | 说明                                                        |
|:----------------------------|:------------------------------------------------------------|
| `JmAlbumDetail.is_favorite` | `bool`，HTML 网页端与 API 移动端双端识别本子收藏状态。      |
| `JmAlbumDetail.liked`       | `bool`，HTML 网页端与 API 移动端双端识别本子点赞/喜欢状态。 |

#### 插件系统

| 功能                         | 说明                                                                                                                                                                                                       |
|:-----------------------------|:-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `plugin_dependencies` 声明   | 插件基类新增 `plugin_dependencies` 类属性声明运行时依赖，并提供 `required_dependencies_for(kwargs)` 钩子按配置动态扩展（如 `zip` 按加密方式追加 `pyzipper`/`py7zr`，`img2pdf` 启用加密时追加 `pikepdf`）。 |
| `dependencies_strategy` 配置 | 新增 `plugins.dependencies_strategy`，支持三种策略：`failed-fast`（默认，缺失即报错并给出安装指引）、`auto-install`（自动 pip 安装）、`ignore-only-log`（仅警告不阻断）。                                  |
| `[plugins]` extras           | `pyproject.toml` 新增 extras，`pip install jmcomic[plugins]` 一次性安装全部插件可选依赖（`img2pdf`、`pikepdf`、`psutil`、`py7zr`、`pyzipper`、`rich`、`browser_cookie3`）。                                |
| 已有插件依赖补齐             | 为 `usage_log`、`download_progress`、`auto_set_browser_cookies` 等已有插件补齐 `plugin_dependencies` 声明。                                                                                                |
| `calibre_metadata` 插件      | 在 `after_album` 阶段生成 Calibre 可识别的 `metadata.opf`，支持 `include_cover` 下载封面、`fields` 自定义元数据；OPF 生成由 `jmcomic-calibre` 提供。impl by [@yifenliwu](https://github.com/yifenliwu)。   |

### Changed

| 变更点                                           | 说明                                                                                                                       |
|:-------------------------------------------------|:---------------------------------------------------------------------------------------------------------------------------|
| `zip` 插件 `encrypt` 校验                        | 新增参数类型校验，非法标量（如 `encrypt: enabled`）在初始化阶段即拦截并给出清晰报错，不再等到运行时抛出 `AttributeError`。 |
| HTML 登录接口返回值更新                          | `POST /login` 密码错误时 HTTP 200 误判为成功，增加 `status == 1` 严格校验并提取错误信息。                                  |
| API `page_count` / `pub_date` 字段适配最新返回值 | `page_count` 正确映射为全本总图片数（`total_photos`），`pub_date` 格式化为发布日期。                                       |
| `PhotoConcurrentFetcherProxy` 代理委托           | 补齐 `__getattr__` 委托，修复底层客户端方法丢失的问题。                                                                    |

## [2.7.6] - 2026-09-09

### Summary

本次更新支持 API 与 HTML 客户端的添加与取消收藏功能，新增收藏夹列表专用排序常量，并同步禁漫 APP 2.1.6 移动端版本号。

### Added
- 新增 `delete_favorite_album` 接口，支持 HTML 网页端、API 移动端及异步客户端取消漫画收藏。
- 新增收藏夹专用排序常量 `JmMagicConstants.ORDER_FF_FAVORITE_TIME`（按收藏时间排序）与 `JmMagicConstants.ORDER_FF_UPDATE_TIME`（按更新时间排序），并作为收藏夹接口默认参数。
- API 客户端内部新增 `toggle_favorite_album` 复用方法，并在 `add_favorite_album` 与 `delete_favorite_album` 中增加操作类型强校验，防止底层 Toggle 接口误操作。

### Changed
- 更新禁漫移动端版本号至 `2.1.6`。

## [2.7.5] - 2026-08-25

### Summary

本次更新修复网页端收藏夹总数误解析，并同步禁漫 APP 2.1.2 的移动端版本号。

### Fixed
- 修复收藏夹页面改版后，总数正则优先命中 CSS 尺寸、导致 `JmHtmlClient.favorite_folder().total` 错误返回 `50` 的问题。

### Changed
- 更新禁漫移动端版本号至 `2.1.2`。
- `RequestRetryAllFailException` 现在会保留并输出各域名、各次重试的原始异常，便于定位真实失败原因。

## [2.7.4] - 2026-08-09

### Summary

本次更新让同步和异步下载进度更直观、下载结果更易处理，还可以分页浏览全站评论并直接获取当前页码。

### Added
- 新增 `download_progress` 插件：`jmcomic` 命令安装 `rich` 后默认启用，可通过 `--no-progress` 关闭自动启用；同步和异步下载在交互终端中默认展示最近 6 条日志，并在下方显示彩色的本子、章节两级进度；支持通过 `log_file` 和 `terminal_log_lines` 自定义日志文件与终端日志行数；IDE 运行面板等不支持动态界面的环境只在结束后输出汇总；完整日志写入文件且不再重复输出 `INFO` 字段。

![download_progress 插件效果](https://raw.githubusercontent.com/hect0x7/JMComic-Crawler-Python/v2.7.4/assets/docs/sources/images/download_progress_terminal.png)

- 新增下载清单 `DownloadManifest`，聚合一次顶层下载产生的图片路径和导出文件。
- `DownloadResult` 新增 `manifest` 和 `duration` 属性，同时保持原有二元组解包兼容性。
- 新增获取全站评论分页及生成器 API，支持 HTML、API 和异步 API 客户端。
- 搜索、分类、收藏夹和评论分页结果新增 `page_number` 字段，可直接获取当前页码。
- GitHub Actions 下载支持压缩图片，减少最终压缩包体积。

### Changed
- `JmDownloader.use()` 和 `JmAsyncDownloader.use()` 现在会记录替换前后的 Downloader class，异步下载 API 也会使用已替换的默认异步 Downloader。
- 同步与异步下载流程统一记录成功下载及缓存命中的图片，并使用图片插件处理后的最终保存路径。
- `result.duration` 记录从调用下载 API 到返回所用的总时间；本子、章节和图片实体分别记录各自的下载耗时。
- Feature 根据当前 `TaskContext` 判断顶层下载类型，不再需要额外传入 `feature_from`。
- ZIP、PDF 和长图插件产物按文件后缀登记到下载清单。
- 详情缓存返回独立干净副本，避免下载路径、耗时等状态污染后续缓存结果。
- `JmAlbumComment` 新增可读的字符串输出，支持直接打印评论。
- 完善 HTML 评论解析，补齐全站评论中的本子 ID 和用户 ID。
- 全站评论生成器分别使用 API 总页数和 HTML 重复页判断结束，避免两类响应混用同一停止条件。
- 使用 `--no-progress` 但 Option 已配置 `download_progress` 时，在固定启动面板中显示冲突提醒。
- GitHub Release 改为从对应版本的 `CHANGELOG.md` 生成发布说明，并支持手动触发发布流程。
- 重写下载返回值与异步下载文档，统一使用同时兼容 GitHub 和 MkDocs 的提示及折叠语法。
- 综合插件示例并入插件教程，移除使用价值较低的“模块自定义”教程，并将日志接管方式迁移到日志教程。

### Removed
- 按照弃用计划移除 `jmcomic.cl` 兼容模块，请使用 `jmcomic.cli`。

## [2.7.3] - 2026-08-03

### Added
- 新增获取本子评论的 API。
- 新增任务上下文，可按任务维度标记、传播和收集日志。

### Changed
- 精简下载 API 参数。
- 兼容 `jm-view-server` 项目改名。
- 完善任务日志及下载 API 使用文档。

## [2.7.2] - 2026-07-16

### Added
- 异步 API 新增 `categories_filter_gen`。

### Changed
- 更新 JM 内置域名。
- 完善异步 API、测试和异步使用文档。

### Removed
- 移除已经失效的 GitHub 域名抓取实现。

## [2.7.1] - 2026-07-04

### Changed
- 优化异步请求的重试配置。
- 调整批量下载返回值类型。
- `IndexedEntity` 继承 `Sequence`，支持标准切片协议。
- 更新 README 导览图。

## [2.7.0] - 2026-06-15

### Added
- 新增完整的异步 Client、Downloader 和下载 API。
- HTML 正则解析失败时自动保存网页内容，方便定位解析问题。
- 新增同步与异步下载性能 Benchmark。

### Changed
- 补充异步 API 相关文档并优化既有文档。
