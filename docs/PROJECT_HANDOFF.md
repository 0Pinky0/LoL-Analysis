# LoL Arena 3×6 Analytics — Project Context & Handoff Guide

> 本文档为跨设备迁移（至 `mypc` `D:\0Projects\LoL-Analysis`）后的完整项目上下文、数据底座、合规红线与常用命令速查表。新会话中阅读本文档即可无缝接续所有研究与工程进展。

---

## 1. 项目概览与架构分层

本项目专注于 **英雄联盟斗魂竞技场（3v3v3v3v3v3，Queue `1750` 主队列，18 人 6 支 3 人小队，前 3 名获胜）** 的深度实证研究与交互决策工具，采用 **Bronze → Silver → Gold → Web** 四层架构：

- **Bronze 原始层（`data/raw/`）**：按平台/版本分片的 `zstd` 多帧压缩对局 JSONL（`RawShardWriter`）+ SQLite 断点状态库（`data/state/crawler.sqlite`，BFS 雪球爬虫支持任意中断与无缝续爬）。
- **静态三源维表（`data/static/` + `data/silver/dim_*`）**：
  - 融合 **Data Dragon** + **CommunityDragon**（`en` / `zh` / `ko` 三语 + `items.cdtb.bin.json` + 三语 `lol.stringtable.json` 动态公式求值，`tooltip_parser.py`）+ **Meraki Analytics** 技能机制拆解（`dim_champion_taxonomy`）。
- **Silver 明细层（`data/silver/fact_arena_*`）**：Polars / PyArrow 构建的分区 Parquet 表（`matches`、`bans`、`subteams`、`synergy_pairs`、`participants`、`participant_augments`、`participant_items`），内含属性锻体（Stat Anvil）ITT 构建模式识别与开黑标记。
- **Gold 研究与模型层（`data/gold/research/patch=16.23/`）**：
  - **Phase 1（软聚类实证定位）**：`features.py`、`clustering.py`、`benchmark.py`、`report.py`。在 10,555 局 / 190,116 人次上自动发现 **K=8 大 3×6 实证行为原型**（KR / EUW1 / NA1 跨大区余弦一致性 **0.9982**），Match-Grouped 5-Fold CV 验证实证软概率 `M2.5` 显著优于单卡加性基线 `M0` 与官方职业分类 `M1/M2`（`p = 0.0006`）。
  - **Phase 2A（48 维细粒度机制与非线性协同）**：`mechanics.py`、`phase2a.py`。拆解 173 英雄技能机制与局内挑战遥测，构建 48 维小队机制特征（`M3b` / `M3c` 显著击败 `M2.5`，`p = 0.0021`），量化了射程纵深、混伤熵、普攻/技能分化与**双软辅陷阱**等核心结构规律。
  - **Phase 2B-1（3人阵容顾问 `advisor.py`）**：缓存 `advisor_model.json`，运行时**纯 NumPy 零重依赖推理**（不加载 `sklearn`/`scipy`/`polars`），支持 1 人查蓝图、2 人补第 3 人、3 人 9 维协同归因诊断与一键单换优化。
  - **Phase 2B 专题（锻体流 Stat Anvil 因果防偏引擎 `anvil.py`，仅本地私用）**：缓存 `anvil_model.json` 与 `anvil_report.md`。严格采用 **ITT（意向锻体 `shardblade_confirmed ∪ anvil_attempt`）** 消除「活到后期才出碎片之刃 220012」的幸存者偏差，并基于 13,149 支锻体小队（`X=1`: 10,331；`X=2`: 1,733；`X=3`: 1,085）建立分模式层次部分池化模型，支持单卡 ITT 差异分析与锚定 `X ∈ {1, 2, 3}` 人锻体时的阵容优先级变化及角色分配。
- **Web 交互应用（`src/lol_analysis/web/`）**：
  - FastAPI + 内存 DuckDB + 原生三语前端（`i18n.js` / `tooltip.js` / `app.js`，支持 **English 默认 / 中文 / 한국어** 全链路无残留切换）。
  - 包含：3人阵容顾问、173 英雄定位与机制图谱、英雄与阵容榜（全表头点击排序）、独立英雄详情页（`#champion/<id>`）、个人战绩复盘、LoLalytics/OP.GG 风格紧凑海克斯与装备图鉴（阶位渐变着色 + 官方属性色标与小图标悬浮公式浮窗），以及由 `--enable-local-anvil` 严格门控的**本地私用锻体实验室**。

---

## 2. 当前本地数据资产规模（Patch `16.23`）

- **有效 3×6 对局**：`10,555` 局（KR / EUW1 / NA1 均衡覆盖，总索引含历史版本共 `10,572+` 局，`63,330` 支 3 人小队，`190,116` 人次）
- **研究报告位置**：
  - `docs/research/`：前期数据架构规划、英雄定位方法论审阅、16.23 定位研究方案
  - `data/gold/research/patch=16.23/phase1_report.md`：Phase 1 软聚类与多态性报告
  - `data/gold/research/patch=16.23/phase2a_report.md`：Phase 2A 48 维机制与交互报告
  - `data/gold/research/patch=16.23/anvil_report.md`：锻体流 ITT 与 X=1..3 锚定专题报告

---

## 3. 严格安全与 Riot 合规红线（必读）

1. **密钥保护**：**绝不**打印、记录或提交 `api-key.txt` 与 `.env`。
2. **公网部署（`https://z-foundry.com/lol-arena/`，腾讯云 `ssh tx`）合规边界**：
   - 公网站点**严禁**暴露任何**海克斯强化胜率/名次**、**斗魂装备胜率/名次**或**属性锻体（Stat Anvil）胜率/评级**；
   - 公网同步数据时**绝不上传** `anvil_*` 文件、`v_arena_augment_stats.parquet`、`v_arena_item_stats.parquet`，且公网环境 `enable_local_anvil` 必须保持默认 `False`（此时 `/api/anvil/*` 强制返回 `403`）。
3. **腾讯云 `tx` 内存预算（961 MiB RAM 小实例）**：
   - `/opt/lol-analysis/` 为非 Git 目录（通过打包 `src/` + `config/` 及精简后的 `data/` `scp` 部署，`systemd` 服务名为 `lol-arena-web.service`）；
   - `advisor.py` 运行时必须保持纯 NumPy 导入（由 `tests/test_web_app.py::test_advisor_runtime_import_is_numpy_only` 守护），上传 `tx` 前将 `fact_arena_participants` 中的 `challenges_json`/`missions_json` 置为 `"{}"` 可将匿名内存稳定控制在 ~140 MB。

---

## 4. `mypc` 本地开发常用命令速查（Windows PowerShell）

> `mypc` 根目录 `.env` 已配置 `HTTPS_PROXY=http://127.0.0.1:7897` 与 `NO_PROXY=127.0.0.1,localhost`，`load_settings()` 会自动读取，无需每次手动导出代理环境变量。

```powershell
# 1. 代码检查与全量测试（当前 39/39 通过）
.venv\Scripts\ruff.exe check src tests scripts
.venv\Scripts\pytest.exe -v

# 2. 查看爬虫断点状态与本地分片统计
.venv\Scripts\lol-arena.exe status

# 3. 启动本地完整版 Web（含本地私用锻体实验室）：http://127.0.0.1:8000/
.venv\Scripts\lol-arena.exe serve --host 127.0.0.1 --port 8000 --enable-local-anvil

# 4. 续爬对局 & 刷新 Silver ETL（示例）
.venv\Scripts\lol-arena.exe crawl --platform kr --max-matches 500 --target-patch 16.23
.venv\Scripts\lol-arena.exe etl

# 5. CLI 阵容顾问 & 锻体顾问（示例）
.venv\Scripts\lol-arena.exe advise 腕豪 金克丝
.venv\Scripts\lol-arena.exe advise-anvil 腕豪 金克丝 --anvil-slots 1
```
