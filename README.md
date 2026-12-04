# LoL Arena Analysis (`lol-analysis`)

英雄联盟 **斗魂竞技场（Arena）** 对局数据抓取、通用静态数据同步、Medallion 分层存储与 DuckDB 本地分析工程。

## 架构概览

- **数据源**：
  - 对局数据：Riot 官方 API（`ACCOUNT-V1` + `LEAGUE-V4` 种子引导 + `MATCH-V5` 斗魂队列 `1700`，仅拉取结果 JSON，无需时间线）。
  - 通用静态数据：Data Dragon（官方版本/英雄/装备/召唤师技能） + CommunityDragon（补齐 600+ 海克斯强化、430+ 竞技场与棱彩装备及队列字典）。
- **分层存储**：
  - `data/state/crawler.sqlite`：SQLite 抓取状态机、雪球队列、全局去重与断点续传。
  - `data/raw/`（Bronze）：按 `platform/patch` 分片的 `.jsonl.zst` 不可变原始对局归档。
  - `data/silver/`（Silver）：按 `patch` 分区的 Parquet 事实表与维表（`fact_arena_matches`、`fact_arena_subteams`、`fact_arena_participants`、`fact_arena_participant_augments`、`fact_arena_participant_items`、`dim_*`）。
  - `data/gold/arena_analytics.duckdb`（Gold）：DuckDB 分析数据库与预置视图（英雄表现、海克斯强化统计、双人组合、装备统计）。

## 快速开始

```powershell
# 1. 安装依赖
uv sync --extra dev

# 2. 同步最新版本的静态数据（英雄、竞技场/棱彩装备、海克斯强化、队列）
uv run lol-arena sync-static

# 3. 检查 Riot API Key 是否有效（默认读取根目录 api-key.txt 或 RIOT_API_KEY 环境变量）
uv run lol-arena check-key --platform kr

# 4. 抓取斗魂竞技场对局（支持自动种子引导或指定 Riot ID，自动雪球扩展 16 人局内玩家）
uv run lol-arena crawl --platform kr --max-matches 100
# 或指定已知斗魂玩家作为种子：
uv run lol-arena crawl --platform kr --seed "PlayerName#KR1" --max-matches 200

# 5. 运行 ETL 将原始 .jsonl.zst 转为 Silver Parquet 并刷新 DuckDB 分析视图
uv run lol-arena build-silver

# 6. 查看采集进度与快速分析统计
uv run lol-arena status
uv run lol-arena summary

# 7. 启动合规版网页 Demo（本地 http://127.0.0.1:8000/，线上可反代至 z-foundry.com/lol-arena/）
uv run lol-arena serve --host 127.0.0.1 --port 8000
```

## 腾讯云部署与 Personal Key 申请

参见 [deploy/DEPLOY.md](deploy/DEPLOY.md)，内含：
- `z-foundry.com/lol-arena/` 子路径 Nginx 反代与 `https://z-foundry.com/riot.txt` 校验配置（[deploy/nginx-z-foundry-lol-arena.conf](deploy/nginx-z-foundry-lol-arena.conf)）
- `systemd` 常驻服务与 `Docker Compose` 配置
- Riot Personal API Key 申请说明模板与合规自检

> **提示**：Riot Development API Key 每 24 小时过期，过期或重新生成后直接覆盖 `api-key.txt` 即可继续断点续传抓取，已入库对局不会重复拉取。

## Legal Disclaimer

LoL Arena Review (`z-foundry.com/lol-arena`) isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties. Riot Games, and all associated properties are trademarks or registered trademarks of Riot Games, Inc.

