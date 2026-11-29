# 来源与致谢 (Credits)

## 上游项目

本仓库（`J.E.T.S`）是下列开源项目的衍生版本：

- **JMComic-Crawler-Python** — 作者 [hect0x7](https://github.com/hect0x7)
- 上游地址：<https://github.com/hect0x7/JMComic-Crawler-Python>
- 许可证：MIT（见 [LICENSE](./LICENSE)），原始版权归 hect0x7 所有，未做任何删改

上游提供了禁漫（JMComic）的 Python 客户端、下载器、插件机制与 `option.yml` 配置体系，本项目的下载内核、任务模型与命令行能力都建立在它之上。没有这个项目，就没有这里的任何东西。

## 本仓库新增的部分

在保留上游源码与许可的前提下，本仓库增加了 `hud/` 目录下的一套本地 Web 控制台（下称 HUD），以及配套文档：

- **HUD 服务端**：`hud/app.py`、`hud/server.py`、`hud/core.py` —— 本地 HTTP 服务 + SSE 实时事件 + 任务队列
- **下载与修复**：队列管理、进度与章节/图片粒度统计、缺页检测与「一键修复」（`hud/repair.py`）
- **VPN 模块**：mihomo 内核下载与守护、订阅导入（含 Cloudflare 轮换与 `?flag=clash` 协商）、规则匹配、网络体检、开机自启与崩溃自愈（`hud/vpn.py`）
- **定时任务**：五档节奏（大运/轿车/飞机/火箭/闪电）、VPN 路由联动自动降档、风控惩罚与慢回升、每日流量预算（`hud/schedule.py`）
- **前端**：`hud/web/`（原生 JS，无构建步骤）
- **文档**：`部署说明.md`、`CHANGELOG.md`

HUD 部分的代码为本仓库原创，同样以 MIT 许可提供。

## 与上游的关系

- 本仓库**不跟随上游更新**，也不向 `hect0x7/JMComic-Crawler-Python` 提交 Pull Request。
- 上游的 GitHub Actions 工作流、Issue 模板、`CONTRIBUTING.md` 与自动发版流程已从本仓库移除，避免误触发上游的发布/测试流水线。
- 如果你要向上游提 issue 或 PR，请直接去上游仓库；那里的规则（PR 指向 `dev`、发版走 `v版本号:` 提交等）与本仓库无关。

## 第三方组件

- [mihomo](https://github.com/MetaCubeX/mihomo)（Clash Meta 内核，GPL-3.0）—— 由 HUD 在用户本机按需下载运行，不随本仓库分发
- [curl_cffi](https://github.com/lexiforest/curl_cffi)（MIT）—— TLS 指纹模拟，用于订阅下载
- [wintun](https://www.wintun.net/)（WireGuard 项目，GPL-2.0）—— TUN 模式所需驱动，由 HUD 按需下载，不随仓库分发
