# FANZA Rankings

FANZA 月度／年度榜单的抓取、聚合与展示项目。前端使用 Vue 3 + Vite，后端使用 Python 标准库 HTTP 服务，GitHub Actions 每天补齐缺月并刷新上个月的完整榜单，服务器部署使用每月定时任务。

---

## 部署方式

按使用场景从易到难，提供四种部署方式，可任选其一。

### 方式一：Docker Compose（推荐）

适合大多数 VPS／本地环境。容器内完成前端构建、Python 依赖安装、nginx + cron 配置。

```bash
docker compose up --build -d
```

启动后访问 <http://127.0.0.1:5174/>。

数据目录挂载在 named volume `fanza-rankings_fanza-data`，首次启动会从镜像内 `data/` 复制种子数据进去；之后爬虫更新会直接写入该 volume。

### 方式二：Docker Compose（预构建前端，低内存 VPS）

如果 VPS 内存较小（< 1 GB），无法在容器里跑 `npm run build`，可以在本机预先构建好前端产物，再用精简版镜像启动。

```bash
# 1. 本机构建前端（仅一次或前端有变更时执行）
cd web && npm ci && npm run build && cd ..

# 2. 使用预构建版 compose 启动
docker compose -f docker-compose.prebuilt.yml up --build -d
```

对应文件：[Dockerfile.prebuilt](Dockerfile.prebuilt)、[docker-compose.prebuilt.yml](docker-compose.prebuilt.yml)。

### 方式三：裸机／VPS（systemd + nginx + cron）

不依赖 Docker，直接用系统 nginx 提供静态文件、用 systemd 守护 Python API、用 systemd timer 触发月度抓取。

前置依赖：`nginx`、`python3.10+`、`python3-venv`、`nodejs >= 22.12`、`npm`、`rsync`。

```bash
sudo deploy/bare-metal/install.sh
```

脚本会自动完成：

- 在 [web/](web/) 内执行 `npm ci && npm run build`
- 同步前端产物、爬虫脚本、种子数据到 `/var/www/ranking-site/`
- 创建 Python venv 并安装 [crawler/requirements.txt](crawler/requirements.txt)
- 注册 systemd 服务 `fanza-rankings-api.service` 与定时器 `fanza-rankings-cron.timer`
- 部署 nginx 站点配置到 `/etc/nginx/conf.d/fanza-rankings.conf`

常用运维命令：

```bash
systemctl status fanza-rankings-api          # 查看 API 服务
journalctl -u fanza-rankings-api -f          # 实时日志
systemctl list-timers | grep fanza-rankings  # 查看下次抓取时间
systemctl start fanza-rankings-cron.service  # 手动触发一次抓取
```

相关文件位于 [deploy/bare-metal/](deploy/bare-metal/)。

### 方式四：本地开发模式（无 Docker）

适合修改前端／爬虫脚本时本地调试。

```bash
# 终端 1：前端 dev server（内置 /api 代理与 /data 访问）
cd web && npm install && npm run dev

# 终端 2（可选）：手动触发爬虫
cd crawler && python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python crawl_fanza.py --month 2026-04
python aggregator.py
```

Vite dev server 默认监听 <http://127.0.0.1:5173/>，已在 [web/vite.config.js](web/vite.config.js) 中内置 `/api/ensure-ranking` 与 `/data/` 处理逻辑，无需另起 Python API。

---

## 数据自愈机制

启动和读写数据时会比较运行目录与镜像／仓库内的种子数据：

- `2026-01` 之后月份如果在线拉取失败或 FANZA 返回空榜，会自动从仓库 [data/raw/](data/raw/) 的种子数据回填。
- 如果运行目录里的月份文件缺失、损坏或比种子数据更不完整，会用种子数据修复。
- 成功在线抓取到非空月榜时会覆盖保存该月数据，保证每月 1 号补全上个月后以最新完整数据为准。
- 只有在目标月份结束后抓取到完整 100 条、名次无缺失的快照才会写入 `complete_month: true`，聚合结果中也会输出 `months_complete`。月中快照不会因为日期变化被自动标记为完整。
- 空榜、部分榜单、重复 ID/名次或在线失败均返回非零状态，并保留已有有效数据；旧缓存不会被视为本次采集成功。
- JSON 和封面使用临时文件加原子替换，避免中断时留下半写入文件。自动更新与 API 补采通过文件锁串行执行。
- 封面最多 4 路并发下载，失败保留旧封面或使用远程 `cover_url`；`--skip-covers` 可只更新榜单。

## 月度自动抓取

| 部署方式             | 触发机制        | 时间（Asia/Shanghai） |
| -------------------- | --------------- | --------------------- |
| 方式一／二（Docker） | 容器内 `crond`  | 每月 1 日 03:00       |
| 方式三（裸机）       | `systemd timer` | 每月 1 日 03:00       |
| 方式四（本地开发）   | 手动执行        | —                     |

实际执行的脚本均为 [crawler/run.sh](crawler/run.sh)，使用统一入口 [crawler/update_rankings.py](crawler/update_rankings.py)：先同步种子数据，从新到旧补齐 `2026-01` 起缺失或未完成的月份，同时刷新上个月，最后重新聚合 [data/ranking.json](data/ranking.json)。每月失败最多重试 3 次；单月失败不会丢弃其他月份的成功结果，整个命令最终仍返回失败状态。

## 手动触发某月抓取

页面切换到 FANZA 月度或年度榜单时，如果本地缺少对应月份，会调用：

```text
/api/ensure-ranking?months=YYYY-MM
```

也可以在容器内（或裸机部署目录）手动执行：

```bash
python crawler/crawl_fanza.py --month 2026-04
python crawler/aggregator.py
```

## 数据资源致谢

感谢 [jinjier.art/sql](https://jinjier.art/sql) 提供的数据资源支持，本项目引用了其公开数据资源用于榜单数据补全与校验。

## 使用 GitHub Actions 自动采集并写回仓库

如果你希望不用常驻服务器，也可以直接让 GitHub Actions 每月自动执行爬虫，并把最新 `data/` 提交回仓库。

### 1) 自动与手动采集

工作流：[.github/workflows/update-fanza-ranking.yml](.github/workflows/update-fanza-ranking.yml)。

- 每天 UTC 19:17（北京时间次日 03:17）触发，漏跑后下一天可补偿。
- 默认补齐 `2026-01` 起缺失或未完成的月份，并刷新上个月；已有完整历史月份不会重复抓取。
- `workflow_dispatch` 支持 `month`（`YYYY-MM`，只重抓该月）与 `skip_covers`（跳过封面下载）。输入通过环境变量传入并校验，不直接拼入 shell。
- 使用 Python 3.11、`actions/checkout@v6` 和 `actions/setup-python@v6`。所有运行日期按 `Asia/Shanghai` 计算，避免月末日期运算溢出。
- 单月失败会重试，仍失败时工作流标红；已成功采集的数据仍会写回。提交前先暂存 `data/raw/`、`data/ranking.json`、`data/covers/`，因此首次新增的文件也能被检测到。
- 使用并发组串行执行同分支采集；推送前 rebase，避免采集期间其他提交导致普通的非快进推送失败。真正的数据冲突会保留失败状态供检查。

### 2) Actions 权限与停跑排查

- 仓库 `Settings -> Actions -> General` 需要允许运行工作流，工作流声明了 `contents: write` 用于数据写回。
- 定时任务只在默认分支运行，修复必须合并到默认分支才能生效；手动运行时可选择修复分支验证。
- GitHub 可能延迟或跳过定时触发。公开仓库长期无活动时，计划任务也可能被禁用；若页面显示禁用，先启用工作流，再手动运行一次。
- 若日志出现空榜、GraphQL 错误或网络错误，请查看失败月份；不能从旧数据回退的成功日志推断在线采集正常。
- 官方接口能返回哪些历史月份以实时响应为准，不再假定固定“近 5 个月”窗口。无法返回的月份会明确报错，并保留已有历史数据。

### 3) 本地验证与补采

```bash
python3 -m unittest discover -s tests -v
cd web && npm ci && npm test && npm run build && cd ..

# 补齐缺月并刷新上个月
python3 crawler/update_rankings.py --skip-covers

# 指定月份（默认下载封面）
python3 crawler/update_rankings.py --month 2026-10

# 裸机安装的 run.sh 会自动使用安装目录中的 .venv
crawler/run.sh --month 2026-10
```

新增 [CI](.github/workflows/ci.yml) 在代码推送和 PR 中运行 Python 回归测试、前端测试、生产构建与 actionlint 工作流校验，防止重复 YAML 键等错误再次阻断采集。前端使用 Vite 8，需要 Node.js 20.19+ 或 22.12+；Docker 构建使用 Node.js 22。
