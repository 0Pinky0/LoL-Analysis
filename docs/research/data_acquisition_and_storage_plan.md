# 英雄联盟（LoL）数据获取与存储架构规划

本规划针对本地项目目录 `d:\0Projects\LoL-Analysis`，梳理了当前（2026）英雄联盟**对局数据**与**通用静态数据**的主流获取渠道、合规/限流约束，并给出了面向数据分析的**本地优先（Local-First）分层存储方案**与核心表结构设计。

---

## 1. 总体数据流架构

```mermaid
flowchart LR
    subgraph Sources["数据源层"]
        A1["Riot Official API (外服)"]
        A2["本地 LCU + SGP (国服)"]
        A3["Oracle's Elixir / Leaguepedia (职业赛事)"]
        A4["DDragon + CDragon + Meraki (通用静态数据)"]
    end

    subgraph Ingest["采集与调度层"]
        B1["限流器与重试队列 (Token Bucket)"]
        B2["任务状态与去重库 (SQLite)"]
    end

    subgraph Storage["分层存储层 (Medallion)"]
        C1["Bronze 原始归档 (分区 JSONL.zst)"]
        C2["Static 版本快照 (按 Patch 隔离 JSON/Parquet)"]
        C3["Silver 范式化明细 (Hive 分区 Parquet)"]
        C4["Gold 业务宽表与特征 (DuckDB Views / Parquet)"]
    end

    subgraph Analytics["分析与应用层"]
        D1["DuckDB SQL / Polars / Pandas"]
        D2["Jupyter / 可视化看板 / 模型训练"]
    end

    A1 --> B1
    A2 --> B1
    A3 --> C1
    A4 --> C2
    B1 <--> B2
    B1 --> C1
    C1 --> C3
    C2 --> C3
    C3 --> C4
    C4 --> D1
    D1 --> D2
```

---

## 2. 对局数据获取方案对比

英雄联盟的数据生态因**服务器体系不同**存在明显隔离，需根据分析目标选择对应采集通道：

| 方案路线 | 适用范围 | 核心接口 / 数据源 | 鉴权与门槛 | 优势 | 局限与风险 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **路线 A：Riot 官方 API** | 外服（KR/NA1/EUW1/JP1/TW2/SG2 等） | `ACCOUNT-V1`、`LEAGUE-V4`、`MATCH-V5`（含 Timeline） | 免费注册 Developer Portal 获取 Key | 接口规范、字段最全（含分钟级坐标/事件/Challenges）、可大盘采样 | 不覆盖国服；Dev Key 每 24h 过期且限流严格（需申请 Personal/Production Key） |
| **路线 B：本地 LCU + SGP** | 国服（腾讯服） | 本机客户端 `LeagueClientUx` LCU API + 换取 SGP JWT | 需本机运行并登录国服客户端 | 唯一较稳定的国服方案；SGP 支持 500+ 场历史及高阶统计 | 无法无客户端服务器集群采集；大盘采样受限于客户端会话；腾讯接口偶有变更 |
| **路线 C：Live Client Data API** | 国服/外服单局实时 | `https://127.0.0.1:2999/liveclientdata/allgamedata` | 无需鉴权（仅对局/录像回放中开放） | 零成本高频采集实时状态、属性面板与事件流 | 仅覆盖本机正在游玩或回放的对局，无历史批量抓取能力 |
| **路线 D：职业赛事数据** | LPL/LCK/LEC/LCS/国际赛 | Oracle's Elixir (CSV) + Leaguepedia Cargo API | 公开免费（需遵守来源署名与限频） | 数据已清洗好、可直接做战队/BP/版本趋势分析 | 不含路人排位；部分深度坐标/事件流受限于官方数据门户权限 |

> [!WARNING]
> **关于国服 WeGame / 掌盟外网接口**：腾讯未向外部开发者开放公开战绩 API，且 H5/App 接口存在动态加密签名与高强度风控，**不建议**投入精力逆向抓包。若目标为国服个人/好友/同局复盘，优先走 **LCU + SGP**；若目标为大规模版本胜率/机器学习建模，强烈优先走 **Riot 官方 API（如韩服 KR、欧服 EUW1）**。

---

### 2.1 路线 A 详解：Riot 官方 API 关键要点（2025–2026 现行规范）

1. **ID 体系已全面 PUUID 化**
   - 旧版按召唤师名查询（`by-name`）与 `summonerId` 均已逐步下线，`LEAGUE-V4` 也已提供 `/lol/league/v4/entries/by-puuid/{encryptedPUUID}` 并从 `LeagueEntryDTO` 中移除 `summonerId`。
   - **标准链路**：`Riot ID (gameName#tagLine)` → `ACCOUNT-V1` 换取 `puuid` → `LEAGUE-V4` 查段位 / `MATCH-V5` 查对局列表与详情。
   - **数据库主键原则**：玩家实体必须以 `puuid` 为主键，对局以 `matchId`（如 `KR_7123456789`）为主键。

2. **双层路由机制（Platform vs Regional）**
   - **Platform Routing**（单服接口，如 `LEAGUE-V4`、`SUMMONER-V4`、`CHAMPION-MASTERY-V4`）：`kr`、`jp1`、`na1`、`br1`、`la1`、`la2`、`euw1`、`eun1`、`tr1`、`ru`、`me1`、`oc1`、`tw2`、`vn2`、`sg2`（注：原 `ph2`/`th2` 已于 2025 年合并入 `sg2`）。
   - **Regional Routing**（大区集群接口，如 `ACCOUNT-V1`、`MATCH-V5`）：
     - `asia` → `KR`, `JP1`
     - `americas` → `NA1`, `BR1`, `LA1`, `LA2`
     - `europe` → `EUW1`, `EUN1`, `TR1`, `RU`, `ME1`
     - `sea` → `OC1`, `SG2`, `TW2`, `VN2`

3. **限流机制与采集效率规划**
   - **Development Key**：`20 req / 1s` 且 `100 req / 2min`（每小时理论上限 ~3,000 次请求，约可抓 1,200–1,400 局含 Timeline 的完整对局），每 24 小时需刷新。
   - **Personal / Production Key**：通过 Riot Developer Portal 提交个人分析/工具说明申请，通过后无需 24h 刷新，且可获更高配额。
   - **工程规范**：严禁写死固定 `sleep`，必须解析响应头 `X-App-Rate-Limit`、`X-App-Rate-Limit-Count`、`X-Method-Rate-Limit`、`X-Method-Rate-Limit-Count`，遇到 `HTTP 429` 时严格按 `Retry-After` 退避，并按 `(routing_cluster, method)` 维度维护令牌桶。

4. **大盘采样策略（防止偏差与重复抓取）**
   - **定向玩家模式**：配置玩家列表 → 定时拉取 `MATCH-V5 /ids`（配合 `startTime` 增量游标）→ 过滤已入库 `matchId` → 拉取详情与时间线。
   - **版本大盘模式（雪球 BFS 采样）**：从 `LEAGUE-V4` 按分段（王者/宗师/大师或各 Tier/Division 分页）抽取种子 `puuid` → 限制每人拉取最近 `N` 场排位（`queue=420`）→ 全局按 `matchId` 去重 → 拉取 `match`（必要时再拉 `timeline`）。控制每人采样上限可有效降低“高活跃玩家过度代表”的样本偏差。

---

## 3. 通用/静态数据（Static Data）获取方案

对局 JSON 中绝大多数实体都以数字 ID 出现（如 `championId: 157`、`item0: 3153`、`queueId: 420`、`perkId: 8010`），且**装备属性、英雄数值、技能机制随版本（Patch）频繁改动**。因此通用数据必须采用**“多源互补 + 按版本快照缓存”**策略。

| 数据源 | 定位与职责 | 核心端点示例 | 覆盖内容 |
| :--- | :--- | :--- | :--- |
| **Data Dragon (DDragon)** | 官方基础字典与美术资源 | `https://ddragon.leagueoflegends.com/api/versions.json`<br>`.../cdn/{ver}/data/zh_CN/championFull.json`<br>`.../cdn/{ver}/data/zh_CN/item.json`<br>`.../cdn/{ver}/data/zh_CN/runesReforged.json`<br>`.../cdn/{ver}/data/zh_CN/summoner.json` | 历史全版本列表、英雄基础属性与定位、装备合成树与价格、符文树、召唤师技能、图标资源 |
| **CommunityDragon (CDragon)** | 官方客户端解包补全（强烈建议必接） | `https://raw.communitydragon.org/{ver}/plugins/rcp-be-lol-game-data/global/zh_cn/v1/queues.json`<br>`.../v1/items.json`<br>`.../v1/perks.json`<br>`.../v1/maps.json`<br>`.../v1/cherry-augments.json` | 补齐 DDragon 缺失的 `queues.json`（队列映射）、斗魂竞技场海克斯强化、最新补丁中文描述及客户端元数据 |
| **Meraki Analytics (`lolstaticdata`)** | 精准数值计算补充（按需引入） | `https://cdn.merakianalytics.com/riot/lol/resources/latest/en-US/champions.json` | 结合 LoL Wiki 清洗的精确技能伤害公式、成长比率与装备被动数值（做 DPS/伤害模拟时使用） |

### 版本对齐（Patch Alignment）机制
- 对局元数据中的 `info.gameVersion` 通常形如 `16.23.634.1234`（客户端内部版本号）。
- 提取前两段 `major.minor`（如 `16.23`），在 `versions.json` 中匹配对应的最新小版本（如 `16.23.1`）。
- 采集器每遇到一个新的 `patch`，自动检查本地 `data/static/{patch}/` 是否存在；若不存在则自动拉取 DDragon + CDragon 对应版本快照并生成结构化维表，实现**历史对局与历史版本的严格对齐**。

---

## 4. 数据体量评估与分层存储规划

### 4.1 常见数据体量参考

| 数据单元 | 原始 JSON（紧凑 / 格式化） | Zstd 压缩归档 | 列式 Parquet（分析层） |
| :--- | :--- | :--- | :--- |
| 单局 `Match Details` | ~100–300 KB / ~200–500 KB | ~15–40 KB | ~8–20 KB |
| 单局 `Match Timeline` | ~0.5–1.5 MB / ~1.2–3.0 MB | ~50–150 KB | ~30–100 KB |
| **1 万局（含 Timeline）** | ~8–18 GB | ~0.7–1.8 GB | ~0.4–1.2 GB |
| **10 万局（含 Timeline）** | ~80–180 GB | ~7–18 GB | ~4–12 GB |

> [!TIP]
> **避免海量散落小文件**：在 Windows NTFS 上，若将 5 万局对局存成 10 万个独立 `.json` 文件，目录遍历、Git/备份和杀毒软件扫描都会急剧拖慢速度。原始归档务必采用**分片压缩（如每 500–1,000 局合并写入一个 `.jsonl.zst` 文件）**。

### 4.2 存储技术选型对比

| 方案 | 适用规模 | 优点 | 缺点 | 建议角色 |
| :--- | :--- | :--- | :--- | :--- |
| **SQLite** | 几百 ~ 几万局 | 零部署单文件、强事务、主键去重极稳、生态成熟 | 行式存储，宽表聚合（如百万行算胜率/时间线统计）较慢 | **抓取状态机与任务调度库（必选）**；或超小规模个人复盘主库 |
| **DuckDB + Hive 分区 Parquet** | 几千 ~ 数千万行（千万局级） | 零运维、列式向量化引擎（聚合比行库快 10–100 倍）、原生读 Parquet/JSON、与 Polars/Pandas 零拷贝互通 | 不适合高并发在线事务点更新（OLTP） | **数据分析与特征存储主力（强烈推荐）** |
| **PostgreSQL (+ JSONB)** | 几万 ~ 百万局 | 兼顾并发写入、Web 后端服务与较强 SQL 分析 | 需要本地/Docker 维护数据库实例，列式大聚合不如 DuckDB | 仅当计划长期运行多用户 Web 查战绩后端服务时推荐 |
| **MongoDB** | 任意 JSON 存储 | 原生存嵌套 JSON 零 Schema 成本 | 磁盘占用高、多表关联及统计聚合性能与内存开销不理想 | 不推荐作为本地数据分析主库 |

### 4.3 推荐方案：SQLite（控制层）+ 压缩 JSONL（原始层）+ DuckDB/Parquet（分析层）

采用轻量化 **Medallion（青铜-白银-黄金）三层架构**，兼顾“抓取断点续传”、“原始数据可回放”与“秒级分析查询”：

1. **控制层（`data/state/crawler.sqlite`）**
   - `crawl_players`：`puuid (PK)`、`region`、`riot_id`、`tier`、`rank`、`last_match_ts`、`last_crawled_at`
   - `crawl_matches`：`match_id (PK)`、`region`、`patch`、`queue_id`、`detail_status`、`timeline_status`、`raw_shard_path`、`fetched_at`、`retry_count`
   - `static_versions`：`patch (PK)`、`ddragon_version`、`synced_at`

2. **Bronze 原始数据湖（`data/raw/`）**
   - 按 `source/region/patch/type/` 组织，例如：`data/raw/riot/kr/16.23/matches_0001.jsonl.zst`、`timelines_0001.jsonl.zst`。
   - **价值**：Riot 时常在 `challenges` 或新赛季机制（如新中立资源、海克斯强化）中新增字段；保留不可变原始归档，未来需要提取新指标时直接本地重跑 ETL，**零 API 配额浪费**。

3. **Silver 清洗明细层（`data/silver/`，按 `patch` / `region` 分区的 Parquet 文件，经 DuckDB 统一建视图查询）**
   - **静态维表（Dimensions）**：
     - `dim_champions (patch, champion_id, key, name_zh, name_en, tags, stats...)`
     - `dim_items (patch, item_id, name_zh, gold_total, from_items, tags, stats...)`
     - `dim_runes (patch, rune_id, style_id, name_zh, ...)`
     - `dim_queues (queue_id, map_id, description_zh, is_ranked)`
   - **核心事实表（Facts）**：
     - `fact_matches`（1 局 1 行）：`match_id`, `region`, `platform_id`, `patch`, `queue_id`, `game_creation_ts`, `game_duration_sec`, `is_remake`, `winning_team_id`
     - `fact_teams`（1 局 2 行）：`match_id`, `team_id`, `win`, `first_blood`, `first_tower`, `dragon_kills`, `baron_kills`, `horde_kills`, `rift_herald_kills`, `bans_json`
     - `fact_participants`（1 局 10 行）：`match_id`, `participant_id`, `puuid`, `team_id`, `champion_id`, `team_position`, `win`, `kills`, `deaths`, `assists`, `gold_earned`, `cs_total`, `damage_to_champions`, `vision_score`, `item0..item6`, `primary_rune_id`, `sub_style_id`, `summoner1_id`, `summoner2_id`, 核心 `challenges_*` 常用指标 + `extra_challenges_json`
     - `fact_timeline_frames`（1 局 × 分钟 × 10 人，按需生成）：`match_id`, `minute`, `participant_id`, `pos_x`, `pos_y`, `total_gold`, `xp`, `level`, `minions_killed`, `jungle_minions_killed`, `damage_done_to_champions`
     - `fact_timeline_events`（离散关键事件，按需生成）：`match_id`, `timestamp_ms`, `event_type`, `killer_id`, `victim_id`, `assisting_ids`, `pos_x`, `pos_y`, `item_id`, `monster_type`, `building_type`

4. **Gold 分析宽表层（`data/gold/` 或 DuckDB 物化视图）**
   - 面向具体分析主题预先聚合，例如：
     - `agg_champion_patch_stats`（版本 × 分段 × 位置 × 英雄：场次、胜率、登场率、Ban 率）
     - `agg_lane_matchups`（对位英雄 10/15 分钟经济差、补刀差、单杀率、胜率）
     - `agg_item_build_paths`（核心三件套组合与出装顺序胜率）

---

## 5. 推荐的项目目录规划

在 `d:\0Projects\LoL-Analysis` 下建议采用模块化 Python 工程结构（包管理推荐 `uv` 或 `poetry`）：

```text
d:\0Projects\LoL-Analysis/
├── pyproject.toml                 # 依赖管理（httpx, duckdb, polars/pyarrow, zstandard, pydantic 等）
├── .env.example                   # API Key 模板（真实 .env 写入 .gitignore）
├── config/
│   └── settings.yaml              # 目标大区、采样分段、队列过滤、限流与存储路径配置
├── src/lol_analysis/
│   ├── clients/                   # 外部客户端封装（riot_api.py, lcu_sgp.py, rate_limiter.py）
│   ├── static_data/               # DDragon + CDragon 版本检测、快照拉取与维表构建
│   ├── collectors/                # 采集调度器（种子发现、BFS 爬取、增量更新、断点续传）
│   ├── etl/                       # Bronze JSONL.zst -> Silver Parquet 清洗与字段展开
│   ├── storage/                   # SQLite 状态库操作 + DuckDB 查询/视图管理
│   └── analysis/                  # 复用指标计算（胜率置信区间、对位差、经济曲线等）
├── scripts/                       # CLI 入口（sync_static.py, crawl.py, run_etl.py）
├── notebooks/                     # Jupyter 探索性分析与可视化脚本
├── tests/                         # 解析器、限流器与 ETL 单元测试
└── data/                          # 数据目录（整体加入 .gitignore，不提交大文件）
    ├── state/                     # crawler.sqlite
    ├── static/                    # 按版本缓存的 DDragon/CDragon 原始 JSON 与维表
    ├── raw/                       # Bronze：分区 .jsonl.zst 原始对局与时间线归档
    ├── silver/                    # Silver：分区 .parquet 事实表与维表
    └── gold/                      # Gold：聚合宽表与特征数据集
```

---

## 6. 关键工程避坑指南

1. **PUUID 跨 API Key 加密隔离**
   - Riot 对 `puuid` 按开发者应用（App）独立加密：如果你更换了**不同的 Riot 应用**重新申请 Key，同一名玩家返回的 `puuid` 会完全不同，旧 `puuid` 无法直接用于新 Key 查询（同一应用内刷新的 Dev Key 或升级 Prod Key 需确认 App ID 一致）；不过 `matchId` 全局不变，可作为跨 Key 关联桥梁。
2. **重开局与异常对局过滤**
   - 分析胜率与英雄强度时，必须显式标记并过滤重开局（如 `gameDuration < 300` 或 `participants[0].gameEndedInEarlySurrender == true`），同时注意排除非标准队列（如人机、自定义、无限火力混入排位统计）。
3. **位置字段选择（`teamPosition` vs `individualPosition`）**
   - 召唤师峡谷 5v5 排位分析优先使用 `teamPosition`（Riot 结合队伍 5 人实际分路做过约束校准，确保每队恰好 `TOP / JUNGLE / MIDDLE / BOTTOM / UTILITY` 各一人）；极地大乱斗或斗魂竞技场该字段为空。
4. **Timeline 的抓取代价权衡**
   - 拉取 Timeline 会使 API 请求次数直接翻倍，磁盘体积增加 5–10 倍。如果初期只做英雄/装备/符文胜率与局终统计，建议把 Timeline 设为**可配置开关**，先拉 Match Details，有对线期/热力图/出装顺序分析需求时再按 `match_id` 回补 Timeline。
5. **合规与凭证保护**
   - 绝不将 `RIOT_API_KEY` 硬编码进代码或提交至 Git；若后续申请 Riot Production Key，需提前准备规范的应用说明并遵守 Riot 开发者政策（例如禁止将玩家数据用于规避排位匹配/恶意查分歧视等违规用途）。
