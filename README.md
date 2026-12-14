# GhubFreeBox

![Release](https://img.shields.io/github/v/release/lelewin/GhubFreeBox?label=release&color=22c55e)
![Docker Pulls](https://img.shields.io/docker/pulls/lelewin6/ghubfreebox?logo=docker&logoColor=white&color=2496ed)
![Platform](https://img.shields.io/badge/platform-amd64%20%7C%20arm64-4b5563)
![Python](https://img.shields.io/badge/python-3.8%2B-3776ab?logo=python&logoColor=white)
![License](https://img.shields.io/badge/license-MIT-22c55e)
![Stars](https://img.shields.io/github/stars/lelewin/GhubFreeBox?color=f5b301)

自托管的 GitHub Release 追踪与产物下载服务。粘贴仓库地址，服务按周期检查新版本，自动筛出你需要的产物并下载到本地——安装包、固件、工具二进制、镜像、压缩包一视同仁。只保留最近若干版本，并为每个文件提供支持 Range 的直链，手机、电视盒、下载器、文件管理器都能直接取用。

后端是单个 Python 文件（仅标准库 + SQLite），前端无构建步骤，镜像约 43 MB。适合常驻在 NAS 或小主机上，作为自己的 Release 产物中转站。

```
GitHub Release ──► 关键字筛选 ──► 下载落盘 ──► 保留最近 N 版 ──► 直链分发
                        ▲                            ▲
                    定时轮询                      定时清理
```

> 面板默认无鉴权。请只在内网或 VPN 内使用；确需公网访问时先设置访问令牌并置于 HTTPS 反向代理之后。

[安装](#安装) · [使用](#使用) · [配置](#配置) · [反向代理与公网访问](#反向代理与公网访问) · [API](#api) · [技术架构](#技术架构) · [FAQ](#faq) · [Releases](https://github.com/lelewin/GhubFreeBox/releases) · [Issues](https://github.com/lelewin/GhubFreeBox/issues)

## 核心功能

| 能力 | 说明 |
| --- | --- |
| 版本跟踪 | 支持 `owner/repo` 或仓库链接，创建时回溯最近 30 个 Release；ETag 缓存使无更新时不重复请求 |
| 三种运行方式 | 订阅并下载（默认）／静默下载不通知（照常下载，只是不推送）／仅推通知（只登记版本，不落盘） |
| 产物筛选 | 包含 / 排除两组规则，支持子串、`*` 通配、`re:` 正则；默认排除签名与校验文件 |
| 版本留存 | 保留最近 N 个版本，检查后即时裁剪 + 定期巡检；支持「只下当前版本」的一次性任务 |
| 存放方式 | 按项目 / 版本分目录或全部平铺，随时切换并自动迁移已有文件；项目目录名只取仓库名，重名仓库才带作者前缀 |
| 分发 | 每个产物一个稳定直链，支持 Range / 断点续传；面板内置文件库树形浏览 |
| 网络适配 | 下载通道三选一（直连 / 代理 / 国内加速，默认国内加速），项目可单独指定代理 |
| 通知 | 一个下拉框统一 6 种通知方式（飞书 / 企业微信 / 钉钉 / ntfy / Gotify / Bark），勾选启用、可多渠道同推；标题 / 正文模板自由拼装占位符，预览框直接编辑即改即所见；失败也会告警 |
| 运维 | 概览「最近更新」按发布时间倒序；备份一键导出 / 恢复；日志按体积或天数留存、可导出 TXT |

**适合**：长期跟踪几个到几十个开源项目的 Release，把安装包、固件、工具二进制自动落到共享目录供其它设备取用——追更安卓 APK、OpenWrt / 电视盒固件、命令行工具、静态站点压缩包都行。

**不适合**：多用户权限体系、CDN、公开下载站。本项目面向单人或小团队自用。

## 技术架构

设计原则一句话：**能用标准库就不引第三方**。整个后端只有一个 `main.py`，前端三个文件，没有任何构建步骤。

### 服务端（单文件 Python，零依赖）

- **HTTP 服务**：Python 标准库 `http.server` 起服务（非 Flask/FastAPI），REST 路由 + 静态文件托管 + 下载票校验都是手写的分发逻辑，无需 pip 安装任何东西
- **调度器线程**：后台线程按各项目设置的周期定时检查 GitHub，配合并发数控制与暂停/启用状态
- **GitHub 客户端**：`urllib` 调 Releases API，ETag 缓存命中 304 不重复拉取；支持 Token 提额、代理与国内加速三通道
- **下载通道**：产物下载支持直连 / HTTP 代理 / 镜像前缀加速，失败自动回落，已下载部分断点续传

### 存储（双轨制）

- **SQLite**（WAL 模式）：项目配置、版本记录、日志、全局设置等全部元数据，备份导出即一个明文 db 快照
- **文件系统**：下载的产物按项目/版本分目录或平铺落盘，「保留最近 N 版」的裁剪逻辑直接操作文件并同步数据库记录

### 前端（原生 JS，无框架）

- `index.html + app.js + style.css`，无 Vue/React、无 node_modules、无构建链，改完刷新即生效
- 每 4 秒轮询一次 `/api/state` 拿全局状态渲染页面；下拉框、弹窗、长按手势、批量操作栏均为手写组件
- 面板内的文件下载不直接暴露链接：点击时换取一张 **60 秒有效的一次性下载票**，凭票下载，地址无法转手或猜测

### 自更新机制（覆盖层）

`update.json` 既当版本记录又当覆盖层清单：面板「立即更新」下载新代码后，以覆盖层方式持久保存在数据目录里（`os.execv` 原地换进程生效），重启容器依然有效；之后升级镜像时，覆盖层自动让位给镜像自带的新版本——这就是「懒人升级法」不用频繁拉镜像的原理。

### 发布链路（GitHub Actions）

```
push main ──► 构建 fpk + code.zip ──► GitHub Release
tag v*   ──► Docker 多架构镜像（amd64/arm64）──► ghcr.io ──► 自动同步 Docker Hub
```

### 这个架构的取舍

- **收益**：零依赖单文件——备份/迁移就是拷一个 py + 一个 db；前端改一行不用等编译；出问题排查就是看一个文件；低功耗 NAS 与手机 WebView 上运行时开销最小
- **代价**：没有进程隔离与多副本；状态同步靠轮询而非 WebSocket（换来的是实现简单）；单机 SQLite 决定吞吐上限
- **定位**：这套复杂度分配对「NAS 单机自用工具」是匹配的——花在自更新、下载票、调度器这些刀刃上，没花在框架与基建上

## 安装

### 方式一：飞牛FNOS（fpk）

> ⚠️⚠️⚠️⚠️⚠️ **强烈建议使用网页端安装fpk，笔者使用app安装会提示无法安装，能力有限，此问题暂时搁置，网页端安装正常。
> **一个包同时适配 x86_64 与 ARM64**（纯 Python，无原生二进制）。


1. 从 [Releases](https://github.com/lelewin/GhubFreeBox/releases) 下载最新的 `ghubfreebox-<版本>-all.fpk`
2. 安装入口二选一：
   - **飞牛手机 App**：应用中心 → 右上角「手动安装」→ 选择手机里下载好的 fpk
   - **网页端**：应用中心 → 左下角「手动安装」→ 选择文件
3. 安装向导只需填**服务端口**：默认 `28899`，被占用就换 1024-65535 之间的空闲端口。下载路径不用在向导里填
4. 点桌面图标，或 `http://<NAS地址>:<端口>` 打开面板，到「设置 → 下载目录」里填好存放路径即可开始使用

> 若第 2 步在手机 App 里报「无法安装」，99% 是上面那个「手动安装」开关没开；开一次即可，之后一直有效。

### 方式二：docker-compose
```bash
mkdir -p /opt/ghubfreebox/config      # 数据库与配置
mkdir -p /opt/ghubfreebox/downloads   # 产物存放（挂载为容器内 /data）
cd /opt/ghubfreebox
```

两个目录必须提前创建，且属主需与容器运行用户一致（默认 uid/gid 1000）。Docker 自动创建的挂载目录属主为 root，容器内非 root 用户无法写入，会启动后立即报错。

`docker-compose.yml`：

```yaml
services:
  ghubfreebox:
    image: lelewin6/ghubfreebox:latest
    container_name: ghubfreebox
    restart: unless-stopped
    ports:
      - "28899:28899"                     # 宿主机端口:容器端口
    volumes:
      - "/opt/ghubfreebox/config:/config"
      - "/opt/ghubfreebox/downloads:/data"
    environment:
      - TZ=Asia/Shanghai
    user: "1000:1000"                     # 与宿主机目录属主一致
    extra_hosts:
      - "host.docker.internal:host-gateway"  # 代理跑在宿主机时用
```

启动与访问：

```bash
docker compose up -d
docker compose ps          # 等待 STATUS 变为 healthy，约 10 秒
```

浏览器打开 `http://<宿主机IP>:28899`。

属主不匹配时修正：

```bash
sudo chown -R 1000:1000 /opt/ghubfreebox
# uid 不是 1000 时写进 .env：echo "PUID=$(id -u)" >> .env
```

### 方式三：docker run

```bash
mkdir -p /opt/ghubfreebox/{config,downloads}
sudo chown -R 1000:1000 /opt/ghubfreebox

docker run -d --name ghubfreebox --restart unless-stopped \
  -p 28899:28899 \
  -v /opt/ghubfreebox/config:/config \
  -v /opt/ghubfreebox/downloads:/data \
  -e TZ=Asia/Shanghai --user 1000:1000 \
  --add-host host.docker.internal:host-gateway \
  lelewin6/ghubfreebox:latest
```

镜像内已设 `APP_DATA=/config`、`APP_DOWNLOAD_ROOT=/data`、`APP_PORT=28899`，挂载点一致时无需额外环境变量。`/data` 就是下载目录本体，apk 直接落在挂载的宿主机目录里。

### 方式四：本地构建 / 源码运行

```bash
git clone https://github.com/lelewin/GhubFreeBox.git
cd GhubFreeBox
docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build
```

构建不依赖宿主机 Python：解释器来自 `python:3.12-slim` 基础镜像，唯一外部依赖是首次拉取该镜像（约 50 MB）。

不用 Docker 直接运行需 Python 3.8+，无 pip 依赖：

```bash
APP_DATA=./data APP_DOWNLOAD_ROOT=./data/downloads python3 app/main.py --port 28899
```

### 环境变量

**应用自身读取**

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `APP_DATA` | `/config` | 数据目录，存放 `app.db` |
| `APP_DOWNLOAD_ROOT` | `/data` | 产物存放根目录，必须与挂载点一致；启动时若发现该路径不在任何挂载点下（Docker 场景漏挂），日志会打警告——文件写进容器内部，重建容器即丢 |
| `APP_PORT` | `28899` | 监听端口 |
| `APP_HOST` | `0.0.0.0` | 监听地址 |
| `APP_UNIX` | 空 | 额外监听的 Unix Socket，供反向代理使用 |
| `APP_INSECURE_TLS` | 空 | 设为 `1` 跳过 TLS 证书校验 |
| `APP_HTTP_LOG` | 空 | 设为 `1` 输出每条 HTTP 请求日志 |
| `TZ` | `Asia/Shanghai` | 时区 |

**Compose 插值（不传进容器）**：`APP_PORT`、`APP_CONFIG`、`APP_DOWNLOADS`、`PUID` / `PGID`，建议写进同级 `.env`。

### 更新与卸载

```bash
cd /opt/ghubfreebox
docker compose pull && docker compose up -d
```

升级镜像不影响已下载的产物与项目配置，分别位于 `config/` 与挂载为 `/data` 的下载目录。本项目自 1.0.0 起重新起算版本号，此前 githubUsFree 时期的旧版本发布记录已清理，从旧版本迁移请参考上文「更名与包名变更」。

**懒人升级法：留在旧镜像，直接在面板里点「立即更新」即可。** 打开面板「关于」页点升级，面板代码会以覆盖层方式更新并持久保存在 `config/` 卷里，重启容器也依然生效；之后哪天顺手 `docker compose pull` 升了镜像，覆盖层会自动让位给镜像自带的新版本。不追求镜像版本跟手的话，一年拉不了几次镜像也完全没问题。

```bash
docker compose down          # 停止容器，保留数据
rm -rf /opt/ghubfreebox     # 连同数据库与产物一起删除，谨慎执行
```

### 镜像与标签

| 镜像 | 说明 |
| --- | --- |
| `lelewin6/ghubfreebox:latest` | Docker Hub，国内推荐 |
| `lelewin6/ghubfreebox:<版本>` | 指定版本 |
| `ghcr.io/lelewin/ghubfreebox:latest` | 同一镜像的 GHCR 副本 |

架构为 `linux/amd64` + `linux/arm64`。推送 `v*` tag 时 Actions 自动构建双架构镜像，并同步到 Docker Hub（仓库已配置同步凭据，正常随版本发布即时更新；若某次同步缺失或失败，可先在旧版面板里点「立即更新」应急，或手动拉取 GHCR 副本）。国内服务器建议配置 `registry-mirrors`（如 `docker.1ms.run`）加速拉取。

## 使用

1. **打开面板**：`http://<宿主机IP>:28899`。首次进入无密码；要保护面板与直链，到「设置 → 访问安全」设置访问令牌。
2. **配置 GitHub Token（建议）**：「设置 → 下载通道 → GitHub Token」填个人访问令牌，API 限额从 60 次/小时提升到 5000 次/小时。
3. **添加项目**：概览页粘贴仓库地址，选「立即拉取」（只下这一次）或「加入订阅」（长期跟踪）；表单里可调关键字、保留版本数，保存后立即检查一次。
4. **取用产物**：项目卡片点「版本」查看产物，点文件名下载；不需要的文件点垃圾桶图标删除。
5. **按需接入**：下载通道、通知渠道、存放方式、备份与恢复都在「设置」页。

### 项目字段

| 字段 | 说明 |
| --- | --- |
| 仓库 | `owner/repo` 或 `https://github.com/owner/repo` |
| 运行方式 | 订阅并下载／静默下载不通知／仅推通知；可随时切换，已有文件保留 |
| 包含关键字 | 命中才下载，留空表示全部 |
| 排除关键字 | 命中即跳过，优先级高于包含规则 |
| 保留版本 | 该项目单独保留的版本数，留空跟随全局默认 |
| 轮询周期 | 单独指定检查周期，留空跟随全局 |
| 项目专用代理 | 填写后始终生效，不受全局代理开关影响 |

### 关键字写法

不限于 APK——固件（`.img`、`.bin`、`.itr`）、二进制（`linux-amd64`）、压缩包（`.tar.gz`、`.zip`）、镜像（`.iso`）都是同样的写法。

| 写法 | 含义 |
| --- | --- |
| `.apk` | 文件名包含 `.apk` |
| `arm64-v8a` | 包含该片段，不区分大小写 |
| `Android, v7a` | 逗号分隔，**任一**命中即选中 |
| `arm64&.apk` | `&` 连接，需**同时**包含 |
| `*.apk` | 通配符匹配 |
| `openwrt&23.05` | 同时包含（固件场景示例） |
| `linux&.tar.gz` | 只要 Linux 版压缩包 |
| `re:^app-.*arm64.*\.apk$` | 正则匹配，前缀 `re:` |
| 排除框填 `.sig, .asc` | 命中即跳过 |

包含框留空表示下载全部产物。默认排除 `.sig`、`.asc`、`.sha256`、`.md5`，避免把签名 / 校验文件当成产物。

**空格不是分隔符**，关键字中的空格视为文件名的一部分，`v8a .apk` 通常命中不到任何产物（日志会提示「没有产物命中过滤规则」）。表示「同时满足」用 `&`：

```
arm64&.apk        只要 64 位 apk
arm64,universal   64 位或通用包
```

注意 `v8a.apk` 这类连写会同时命中 `.apk.sig`，保留默认排除项 `.sig` 即可。

### 一次性下载

概览页顶部输入栏粘贴仓库地址后可选版本与文件：

| 按钮 | 行为 |
| --- | --- |
| 立即拉取 | 仅下载本次所选文件。清单里已在本地的文件默认不勾选，避免重复下载 |
| 加入订阅 | 打开添加项目表单并预填仓库地址，转为长期跟踪 |

一次性任务不参与版本保留数量计算、不排定下次检查、任务结束后自动停用，记录折叠在「一次性下载」区域。

### 保留策略

- 仅统计「有产物命中」的版本，按 `published_at` 从新到旧排序
- 保留最近 N 个版本，其余文件与记录一并删除，并清理空目录
- 每次检查后立即裁剪一次；另按「清理间隔」执行全量巡检
- 手动「清理」只做裁剪，不影响保留范围内的文件
- 修改关键字只影响后续拉取，已下载文件仍按「保留 N 版」规则随版本淘汰

### 启用与暂停

项目卡片右上角第一个按钮为「暂停 / 启用」。暂停后不再参与轮询，已下载文件与版本记录全部保留，仍可「立即检查」手动执行。

### 文件存放方式

「设置 → 调度与留存 → 文件存放方式」提供两种布局，切换保存后会立即迁移文件并更新数据库路径；升级后首次启动会做一次全量归位，平时启动不再重复扫描（1.7.6 起）。

**按项目 / 版本分目录（默认）**

```
下载目录 /data/
└── v2rayNG/                    # 目录名只取仓库名：2dust/v2rayNG → v2rayNG
    ├── 2.3.15/v2rayNG_2.3.15-fdroid_arm64-v8a.apk
    └── 2.3.14/v2rayNG_2.3.14-fdroid_arm64-v8a.apk
```

**全部平铺到根目录**

```
下载目录 /data/
├── v2rayNG_2.3.15-fdroid_arm64-v8a.apk
├── v2rayNG_2.3.14-fdroid_arm64-v8a.apk
└── Shizuku_v13.6.0-release.apk
```

- 分目录适合项目多、需要归类；平铺适合直接把目录挂到手机或文件管理器浏览。
- 平铺时不同项目产物同名会自动加 `<tag>__` 前缀，不会互相覆盖。
- **平铺模式下清理旧版本只删对应文件**，不删存放根目录，也不遍历清理其它目录中不属于本程序的文件 —— 把该目录指向已有资料目录时可避免误删。
- 存放目录由挂载决定，面板内不提供输入框（容器读不到 bind mount 来源路径，硬编码会造成误导）。

### 备份与迁移

需要保留的只有 `config/`（数据库）与 `downloads/`（文件）。

**面板导出 / 恢复（推荐）**：「设置 → 备份与恢复」

- **导出备份**：生成 zip（`app.db` 一致性快照 + `meta.json`），浏览器直接下载
- **从备份恢复**：选择 zip → 确认覆盖 → 服务自动重启

备份**只含配置、项目和索引记录，不含已下载的文件**。换设备后把旧 `downloads/` 一起搬过去，或让新机器重新下载。zip 里的 `app.db` 是明文 SQLite，含 Token / Webhook / 访问令牌，**按密码保管**。

**整目录拷贝**

```bash
docker compose stop                     # 先停容器
cp -a /opt/ghubfreebox/config  /path/to/backup/
cp -a /opt/ghubfreebox/downloads /path/to/backup/
docker compose start
```

SQLite 运行在 WAL 模式，**不要**只拷 `app.db` 而漏掉 `app.db-wal`。

## 配置

所有配置在「设置」页修改，存于 SQLite `settings` 表，无需重启。

| 区块 | 包含配置 |
| --- | --- |
| 下载通道 | 直连 / 代理 / 国内加速、代理地址、加速前缀、GitHub Token |
| 调度与留存 | 轮询间隔、清理间隔、默认保留版本数、并发数、存放方式、自动下载开关、日志留存 |
| 通知 | 统一下拉选择渠道（飞书 / 企业微信 / 钉钉 / ntfy / Gotify / Bark）、勾选启用、各渠道 Webhook / 密钥、控制台地址、失败推送、标题与正文模板 |
| 访问安全 | 访问令牌 |
| 备份与恢复 | 导出备份、从备份恢复 |

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `fetch_channel` | `mirror` | 下载通道：`direct` / `proxy` / `mirror` |
| `global_proxy` | 空 | 代理地址，仅通道为 `proxy` 时使用 |
| `poll_interval_hours` | 6 | 轮询周期（小时，支持小数） |
| `cleanup_interval_hours` | 24 | 全量清理周期（小时） |
| `keep_versions` | 2 | 默认保留版本数 |
| `max_concurrent` | 2 | 同时检查 / 下载的项目数 |
| `storage_layout` | `by_project` | 存放方式：`by_project` / `flat` |
| `github_token` | 空 | GitHub Token，限额 60 → 5000 次/小时 |
| `access_token` | 空 | 面板与直链的访问令牌 |
| `auth_session_hours` | 0 | 登录有效期（小时）：在面板输入令牌后该浏览器此期间不再询问，到期重新弹令牌框；0 = 记住这台浏览器。带令牌参数的直链不受此限制 |
| `lan_guard` | 1 | 1 = 非局域网访问面板时顶部弹警示条；HTTPS + 已设令牌视为无风险不弹；可点「永不提示」关闭（仅当前浏览器生效），可整体关闭 |
| `mirror_prefixes` | `https://gh-proxy.com/` | 国内加速前缀，一行一个 |
| `ch_*_enabled` | 飞书默认开，其余默认关 | 各通知渠道启用开关（`feishu` / `wecom` / `dingtalk` / `ntfy` / `gotify` / `bark`），面板下拉勾选框控制 |
| `feishu_webhook` / `feishu_secret` | 空 | 飞书机器人 Webhook 与可选加签密钥，空 = 不推送 |
| `dingtalk_webhook` / `dingtalk_secret` | 空 | 钉钉机器人 Webhook 与可选加签密钥（安全设置选「加签」时填） |
| `wecom_webhook` | 空 | 企业微信群机器人 Webhook（无密钥概念） |
| `ntfy_url` | 空 | ntfy 完整主题地址，如 `https://ntfy.sh/你的topic` |
| `gotify_url` | 空 | Gotify 推送地址（含应用 token） |
| `bark_server` / `bark_key` | `https://api.day.app` / 空 | Bark 服务器与 Device Key |
| `public_base_url` | 空 | 通知按钮使用的控制台地址 |
| `notify_on_error` | 1 | 检查失败时是否也推送 |
| `notify_title_template` | `{project} 版本{tag} 已发布` | 通知标题模板（纯文本单行） |
| `notify_body_template` | `**更新日志**\n{changelog}` | 通知正文模板（支持 Markdown 与多行，留空 = 只发标题） |
| `log_max_mb` | 30 | 日志体积上限（MB），0 = 不限 |
| `log_max_days` | 365 | 日志保留天数，0 = 不限 |

### 通知模板（标题 / 正文）

通知拆成**标题 + 正文**两个模板，都能自由拼装占位符。正文直接在预览框里编辑——框里显示假数据效果，保存时自动把示例值换回占位符；点标签把占位符插到光标处，标题行随标题模板实时刷新。

| 占位符 | 含义 | 示例 |
| --- | --- | --- |
| `{project}` | 项目名 | `v2rayNG` |
| `{tag}` | 版本号（多版本以「、」连接） | `2.3.15` |
| `{size}` | 本批总大小 | `24.7 MB` |
| `{date}` | 发布时间（本地时区） | `2026-11-28 20:34` |
| `{files}` | 文件名（最多 3 个） | `v2rayNG_2.3.15.apk` |
| `{count}` | 文件数 | `2` |
| `{repo}` | 仓库 | `2dust/v2rayNG` |
| `{changelog}` | Release 说明正文，完整不截断 | `- 修复下载失败` |
| `\n` | 换行符，相当于按一次回车 | 通知里另起一行 |

- **标题**：纯文本单行，只取模板第一行；`{changelog}` 与换行符在标题里会被自动剥掉，避免长日志撑爆卡片头
- **正文**：支持 Markdown 与多行（字面 `\n` 会转成真换行）；留空表示该条通知只有标题
- **占位符在渲染阶段统一替换一次**，对下拉里所有通知渠道通用；渠道差异只在格式（Markdown 或纯文本降级）与长度上限（超长自动截断）
- 触发时机是**确实下载到新文件**时推送，ETag 命中 304 无更新时不推

### 下载通道

「设置 → 下载通道」三选一，默认 **国内加速**：

| 通道 | 适用 | 行为 |
| --- | --- | --- |
| 直连 | 网络本身能通 github.com | API 与产物都不走代理、不走镜像 |
| 代理 | 有稳定的 HTTP 代理 | API 与产物都走填写的代理地址 |
| 国内加速 | 没有代理但拉 Release 慢 | 产物优先走镜像前缀，失败自动回落直连 |

项目里单独填的「项目专用代理」始终优先于通道设置。

**代理**：仅支持 HTTP/HTTPS 代理。Clash / Mihomo 的 mixed 端口同时接受 HTTP 与 SOCKS，填 `http://127.0.0.1:7890` 即可；`socks5://` 会被拒绝。容器内的 `127.0.0.1` 指向容器自身，代理在宿主机时用 `http://host.docker.internal:7890`。「测试」按钮会实际请求一次 GitHub API 并返回耗时与剩余限额。选「代理」但地址为空时保存会被直接拒绝。

**国内加速**：GitHub 资源（`objects.githubusercontent.com`）在国内常出现低速或超时。填前缀（每行一个），按顺序拼成「前缀 + 原始下载地址」尝试：

```
https://gh-proxy.com/
https://ghfast.top/
```

切换下载源时已下载部分保留，继续断点续传。留空表示不加速。公共加速服务的可用性与速度会波动，建议配两三个兜底；有隐私要求时用自有代理。

### 通知渠道

「设置 → 通知」是一个统一下拉框，收录 6 种通知方式，每个选项前带勾选框：**勾选 = 启用该渠道，勾多个就多渠道同时推送**；点击选项文字切换到该渠道的配置面板，各家配置各存互不影响。以后新增通知方式就是往下拉里顺延一项。

| 渠道 | 配置 | 说明 |
| --- | --- | --- |
| 飞书机器人 | Webhook、可选加签密钥 | 交互卡片，支持多按钮与 Markdown |
| 钉钉机器人 | Webhook、可选加签密钥 | actionCard 保留按钮；限 20 条/分钟，超了自动排队 |
| 企业微信机器人 | Webhook | Markdown 消息，无密钥；按钮降级为文字链接，限 4096 字节 |
| ntfy | 完整主题地址（如 `https://ntfy.sh/你的topic`） | 支持 Markdown，点通知跳控制台 |
| Gotify | 推送地址（含应用 token） | Markdown extras，按钮降级为文字链接 |
| Bark | 服务器（默认官方）、Device Key | 纯文本降级，点通知跳控制台 |

> **测试状态**：目前仅**飞书机器人**和 **ntfy** 完成实机推送验证（真实设备上收到通知）；企业微信 / 钉钉 / Gotify / Bark 按官方协议实现、离线自测通过，但未做实机实测。遇到问题欢迎提 Issue 反馈。
>
> **按易用度推荐**：**安卓选 ntfy**——装 ntfy App 后订阅一个主题，把 `https://ntfy.sh/你的topic` 填进「主题地址」即可，免注册、免密钥；若 App 里能看到消息却不弹通知，检查系统的通知权限和电池优化白名单。**iOS 选 Bark**——装 Bark App 后复制 Device Key，填进服务器（默认 `https://api.day.app`）和 Key 即可，走 APNs、到达率高。已有飞书团队、需要交互卡片和多按钮的用飞书机器人。

**飞书通知细节**：机器人开启「签名校验」时把密钥填进「加签密钥」，服务端按 `HmacSHA256(key="timestamp\nsecret", msg="")` 计算 `sign` 一并提交。「控制台地址」填手机可访问的地址，消息中的按钮才能跳转；设了访问令牌时不下发下载按钮（直链需鉴权）。

## 安全建议

- **不要将面板直接暴露到公网**。默认无鉴权，任何能访问端口的人都能删除项目、清空文件。优先通过内网、Tailscale 等 VPN 访问。
- 必须公网访问时：设置访问令牌 + 前置反向代理并启用 HTTPS，详见[反向代理与公网访问](#反向代理与公网访问)。
- 容器以非 root 运行，也不挂载 Docker Socket。
- 代理地址若含账号密码，注意 `.env` 与 compose 文件权限（建议 `chmod 600`）。
- 第三方加速前缀会看到你请求的产物地址，敏感私有仓库请改用自建代理或直连。
- `config/app.db` 内含 GitHub Token，备份时按敏感数据处理。

## 反向代理与公网访问

应用只提供 HTTP 服务，TLS、域名、证书全部交给前置反代，应用侧无需任何额外配置。Nginx / Caddy / NPM / Lucky / frp / Cloudflare Tunnel 等任何能把流量转过来的方案都适用，这里不展开具体软件的配置。

**用反代软件时按重要度注意这几点：**

1. **先开启应用内的访问令牌**（「设置 → 访问安全」）——这是最关键的一步。令牌一设，所有 API 与直链都要求鉴权，未携带的请求返回 401。浏览器面板登录一次自动种 Cookie（30 天有效）；aria2 / wget / 电视盒这类带不了自定义请求头的下载工具，直接在直链后拼 `?token=<令牌>`。面板内部的下载按钮不显示也不携带令牌——点击时换取一张 60 秒有效的一次性下载票，凭票下载，地址没法转手也没法猜。
2. **反代上启用 HTTPS**——令牌 Cookie 是明文传输的，裸 HTTP 会被中间人截获。多数反代软件都支持一键签证书，没有公网证书可用 Cloudflare Tunnel（自带 HTTPS）。
3. **别在反代上再叠一层认证**——反代的「安全入口」「Basic 认证」「IP 白名单之外要密码」这类功能会拦掉带 `?token=` 的直链请求（下载工具没有 Cookie），令牌鉴权交给应用自己做就够了。
4. **放宽请求体上限**——备份恢复要上传 zip，把请求体限制放到 200MB 以上，否则恢复接口会失败。
5. **下载路径关掉缓冲与缓存**——大文件经反代时避免占满内存；部分 CDN / 隧道的缓存可能让下载损坏，关掉再试。
6. **飞书通知的「控制台地址」填对外域名**，通知按钮才能从外网跳进面板。

内网穿透（frp / Cloudflare Tunnel / Tailscale 等）本质上等于「反代 + 隧道」，上面几点同样适用；第三方隧道服务能看到传输内容，介意就选自建隧道。若面板能打开但一直报「需要访问令牌」，多半是反代没透传 `Cookie` 头。

## API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 健康检查，无需鉴权 |
| GET | `/api/state` | 全量状态（项目 / 统计 / 最近更新 / 日志 / 调度） |
| GET | `/api/projects` | 项目列表 |
| POST | `/api/projects` | 新建项目 |
| PUT | `/api/projects/{id}` | 修改项目（更换仓库会清空旧记录） |
| DELETE | `/api/projects/{id}?purge=1` | 删除项目；`purge=0` 保留文件 |
| POST | `/api/projects/{id}/check` | 立即检查 |
| POST | `/api/projects/{id}/cleanup` | 立即裁剪 |
| GET | `/api/projects/{id}/releases` | 版本与产物 |
| GET | `/api/releases` | 全部版本 |
| GET | `/api/files/{asset_id}` | 下载产物，支持 Range |
| DELETE | `/api/files/{asset_id}` | 彻底删除已下载产物（文件与记录一并删除） |
| GET | `/api/logs?limit=200&after=0` | 日志 |
| GET | `/api/logs/export` | 导出完整运行日志为 TXT |
| POST | `/api/check_all` | 全量检查 |
| POST | `/api/pause_all` | 全部暂停：停用所有启用中的订阅（一次性任务不受影响），文件保留 |
| POST | `/api/cleanup_all` | 全量清理 |
| POST | `/api/once/preview` | 一次性下载：预览产物 |
| POST | `/api/once` | 一次性下载：按 `{repo, tag, files[]}` 建任务 |
| POST | `/api/proxy/test` | 代理连通性测试 |
| POST | `/api/mirror/test` | 加速源测速 |
| GET | `/api/backup/export` | 导出备份 zip |
| POST | `/api/backup/restore` | 上传备份 zip 恢复，成功后自动重启 |
| POST | `/api/settings` | 保存设置 |

配置访问令牌后，请求需携带 `X-Auth-Token` 请求头或 `guf_token` Cookie。

## FAQ

**GitHub API 提示限流（403）**
未认证请求限额 60 次/小时，项目多或轮询短时必须配置 `github_token`。程序已用 ETag 降低请求量，命中 304 不会重复下载。

**下载速度极慢或卡住**
多为 `objects.githubusercontent.com` 访问问题。把「设置 → 下载通道」切到**国内加速**（默认已是），或切到**代理**并点「测试」。

**在线升级点下去没反应**
1.6.5 起状态行会显示下载百分比与当前下载源。卡在 0% 多半是直连不通 —— 到「设置 → 下载通道」勾选**国内加速**再点一次。「关于」里的「检查更新」按钮可跳过 5 分钟缓存强制重查。

**删掉的文件会不会又被下回来**
会。删除只清掉磁盘文件与下载记录，不改订阅规则 —— 只要下次检查时该产物仍命中关键字，就会自动重新下载。这与「下错了、用不上的包删掉腾空间」的预期一致：想彻底不再下载，请修改该项目的包含 / 排除关键字。

**容器启动后立即退出**
检查挂载目录属主是否与 `user` 一致。Docker 自动创建的目录属主为 root，容器内用户无写权限。

**NAS 上没装 Python，能用吗**
能。镜像内已包含 Python 3.12，只有「源码运行」这一种方式才要求宿主机有 Python 3.8+。

**飞牛手动安装 fpk 报「无法安装」**

按顺序排查：

1. **是不是在用手机 App，且那台 NAS 没开「手动安装」**。这是最常见的原因，跟包无关：飞牛默认关闭手动安装（`manual_install` 默认 `false`），关闭时 App 里点安装会直接弹「无法安装」，日志里是 `Code:10900` 且没有 `manual package installation authorized` 这一行。**处理**：应用中心左侧栏最底部点开「手动安装」并启用，或 `sudo appcenter-cli manual-install enable`，之后 App 就能装。图省事也可以直接用网页端装，不受这个开关影响。
2. **是不是已经装过同名应用**。先在应用详情页卸载再装。
3. **端口是否被占用**。在向导里换一个空闲端口即可。
4. **网页端提交失败**：日志只有 `APP_INSTALL_FAILED` / `INSTALL_INIT_EXCEPTION` / `INSTALL_CALLBACK_EXCEPTION`、没有 `Code:10900`，属于飞牛网页在风险确认后提交安装时的内部异常，与包无关。**处理**：用上面的命令行方式安装，一次成功；这不是文件损坏，反复点网页「继续安装」通常没用。
5. **包是不是自己打的**。手工 `tar czf` 出来的包结构不对，网页版会拒绝。用 `cd fnos && ./build.sh` 调官方 `fnpack` 重新打包。
6. **应用中心日志里是不是 `10237`**。说明包里的 `config/privilege` 把 `run-as` 设成了 `package`，而应用中心的临时目录是 `0700 root`，包用户进不去。本项目的包已改为 `run-as: root` + 启动时 `setpriv` 降权。

排查用：`sudo tail -50 /var/log/trim_app_center/error.log` 与 `.../info.log`。

**忘记访问令牌了怎么办**
令牌以明文存于 `settings` 表，可清空该行后重启容器：

```bash
docker compose exec ghubfreebox python3 -c \
  "import sqlite3;c=sqlite3.connect('/config/app.db');c.execute(\"UPDATE settings SET value='' WHERE key='access_token'\");c.commit()"
docker compose restart
```

**换 NAS / 重装后怎么把数据带过去**
「设置 → 备份与恢复 → 导出备份」得到 zip，在新机器装好后「从备份恢复」选中即可，服务会自动重启。备份只含配置与记录，`downloads/` 里的文件需单独搬运（或让新机器重新下载）。

**恢复后页面一直转圈**
恢复会原地重启进程，通常 2～3 秒。超过 30 秒仍未恢复，检查服务是否在运行；数据目录下有 `app.db.before-restore.<时间戳>`，必要时停服务换回（同时删掉 `app.db-wal`、`app.db-shm`）。

**飞牛安装时填了下载目录，但文件还是落在应用数据目录**
安装这一步会直接拦下来：路径不是绝对路径、上级目录不存在、目录属主是 `root`、属主对目录没有写权限，都会中止安装并给出中文原因（日志在 `/volN/@appdata/ghubfreebox/install.log`）。最常见的是没先授权 —— 到「文件管理」里右键 → 权限，授予 `ghubfreebox` 访问权，重新安装填一次路径。

装好之后才想换目录不用重装：新建 `/volN/@appdata/ghubfreebox/app.env` 写 `GUF_DOWNLOAD_ROOT=/新路径` 后重启应用，或直接改数据目录里的 `download_dir` 文件。

**飞牛装好后想换端口**
重新走一次手动安装，在向导的「服务端口」填新端口即可。端口存在 `/volN/@appconf/ghubfreebox/ports.conf`，安装脚本会同步到应用中心登记、桌面图标和「打开应用」的地址。

**更换仓库后旧数据消失**
同一项目修改 `repo` 会移除旧版本记录与文件，避免数据错配。需要保留请新建项目。

**删除项目时文件也被删除**
默认行为。删除确认弹窗里可取消勾选，仅删除记录。

**面板端口是否需要暴露到公网**
不需要。建议仅在内网或 VPN 中使用；必须暴露时请设置访问令牌。

## 目录结构

```
GhubFreeBox/
├── app/
│   ├── main.py                    # 单文件后端（HTTP + 调度 + 下载）
│   └── web/                       # 前端，无构建步骤
│       ├── index.html
│       ├── app.js
│       ├── style.css
│       └── icon.png               # 站点图标（与 fpk 图标同源）
├── data/                          # 源码运行的默认数据目录（不进仓库）
├── fnos/                          # 飞牛 fpk 打包
│   ├── src/                       # fnpack 项目目录（manifest / app / cmd / config / wizard）
│   ├── assets/                    # 图标源图，不进包
│   └── build.sh                   # ./build.sh → 调官方 fnpack，产物 fnos/dist/*.fpk
├── .github/workflows/docker.yml   # 推送 v* tag 自动构建多架构镜像并同步 Docker Hub
├── Dockerfile
├── docker-compose.yml
├── docker-compose.build.yml       # 本地构建覆盖文件
├── VERSION
└── LICENSE
```

前端是原生 HTML/CSS/JS，由 `main.py` 直接托管，改完刷新即可生效。后端改动后建议先做语法检查：

```bash
python3 -m py_compile app/main.py
node --check app/web/app.js
```

## 参与贡献

- 问题与缺陷请提交 [Issue](https://github.com/lelewin/GhubFreeBox/issues)，附上版本号、部署方式（Compose / docker run / 源码）、相关日志片段；提交前请删除 Token、Webhook、内网地址等敏感信息。
- 代码改动欢迎 PR：请保持单文件后端无第三方依赖、前端无构建步骤的现状，说明改动动机与验证方式。
- 发布流程：更新 `VERSION`、`Dockerfile` 的 `org.opencontainers.image.version` 与 `app/web/index.html` 中的 `?v=` 版本号，打 `v*` tag 触发镜像构建。

## 致谢

感谢 [2dust/v2rayNG](https://github.com/2dust/v2rayNG)、[Shizuku](https://github.com/RikkaApps/Shizuku) 等项目在文档中作为示例出现，以及 [gh-proxy](https://github.com/hunshcn/gh-proxy) 一类公共加速服务为此类工具提供的便利。

## License

[MIT](LICENSE) © GhubFreeBox contributors
