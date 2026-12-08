# Patch 16.23 3×6 斗魂采集与英雄定位/流派图谱研究实施计划

本计划基于 `/grill-me` 访谈中达成的一致决策制定，分 **基建与采集启动（Milestone 1）** 与 **定位重分类及验证闭环（Milestone 2）** 两个阶段推进，所有研究代码模块化沉淀在本机 `d:\0Projects\LoL-Analysis` 中；待 Phase 1 结论验证成熟后再将合规洞察回灌至 `z-foundry.com/lol-arena/`。

---

## 一、已对齐的核心设计决策

| 决策维度 | 最终确认方案 |
| :--- | :--- |
| **核心研究目标** | 聚焦 **173 位英雄在 3×6 斗魂中的真实定位重分类与多态流派图谱**，为后续阵容搭配指导奠基 |
| **最终表示形态** | 双层表示：每个英雄输出「实战原型软归属概率分布 + 流派熵」，高熵摇摆英雄显式拆出 2–3 个主流派子画像 |
| **核心特征与特殊流派处理** | 核心聚类仅用「队内相对占比实战行为 + 静态基础特征」（天然兼容锻体）；装备提炼为正交标签，显式区分 `standard` / `shardblade_confirmed`（含 `220012` 碎片之刃） / `anvil_attempt`（高花费且非饰品装备 ≤ 1）；初期海克斯不进聚类，仅标记高变形海克斯（如 `ADAPt` / 拔剑 / 歌利亚等）做敏感性对照 |
| **要素演进顺序** | 渐进消融：先建官方基线（M0/M1/M2）+ 纯数据软聚类 → 再半自动预标 6–8 个 3×6 客观硬机制标签并人工复核 → 下游阵容预测消融验证 |
| **16.23 采集范围与规模** | **Queue `1750`（标准 3×6）**，锁定 Patch `16.23`（`startTime >= 2026-11-19T00:00:00Z`），**`KR + EUW1 + NA1` 三服并行**，Phase 1 目标 **10,000–15,000 局**（分层段位种子 + 单人单轮上限 10–15 局） |
| **验证与纠偏标准** | （1）内部聚类稳定性 + 跨服一致性（KR vs EUW1 vs NA1）；（2）下游 3 人阵容预测增益（M3 vs M2/M0）；（3）高频同队 PUUID 开黑敏感性检验 + 经验贝叶斯平滑 |

---

## 二、Milestone 1：数据底座升级与本机 `16.23` 启动采集（下一步立即执行）

### 1. 三源英雄定位维表模块（`src/lol_analysis/taxonomy/`）
- **新增 `src/lol_analysis/taxonomy/sync.py`**：
  - 融合三大自动化数据源（按 `patch` 快照存储）：
    1. **Data Dragon** `champion.json`：`legacy_class_primary`、`legacy_class_secondary`、精确基础射程 `attack_range` 及成长面板；
    2. **CommunityDragon** `champions/{id}.json`（并发拉取 173 英雄缓存至 `data/static/raw/{patch}/cdragon_champions/`）：`tag_primary_zh/en`、`tag_secondary_zh/en`（官方 `Tag(s)`）、`attack_type`、`damage_type`、`style`（1–10 普攻/技能倾向）、`playstyle_*` 5 维官方评分；
    3. **Meraki Analytics** `champions.json`：从 `roles` 中精准剥离新版 **13 子类**（`subclass_primary`、`subclass_secondary`）并向上映射至 **7 大类**（`new_class_primary`），补充 `adaptive_type`、`resource`、`positions`。
  - **新增 `config/champion_overrides.yaml`**：
    - 声明式补齐 Meraki 当前缺失的 `805 Locke` 与 `904 Zaahen`（不落魔锋）的新版 Class / Tag，并预留 `override_reason` 字段供你后续微调个别英雄，每次同步自动合并产出 **`data/silver/dim_champion_taxonomy/patch={patch}/data.parquet`**。
  - 在 `cli.py` 集成至 `lol-arena sync-static`（或独立 `lol-arena sync-taxonomy`）。

### 2. 纯 `16.23` 三服并行与防偏采集器升级
- **修复与增强 `StateDB` & `ArenaCrawler`**：
  - `get_pending_matches()` 支持按 `queue_ids` 精确过滤，防止抓取 `1750` 时混入历史残留的 `1700` 待抓局；
  - `crawl` 新增 **`--patch-filter 16.23`**（入库前校验 `normalize_patch(gameVersion) == "16.23"`，不匹配自动标记跳过）与 **`--start-time`**（支持 `YYYY-MM-DD` 字符串，自动转 Unix 秒传入 `MATCH-V5 /ids`）；
  - **分层种子引导**：在 `config/settings.yaml` 扩展为 `SILVER/GOLD/PLATINUM/EMERALD/DIAMOND` 五层各抽 1 页，且默认 `matches_per_player_per_pass: 12`（降低高频肝帝与单一分段偏差）；
  - **新增 `lol-arena crawl-multi` 命令**：使用线程池为 `KR`（`asia`）、`EUW1`（`europe`）、`NA1`（`americas`）并行采集，各自独立消耗对应区域集群的 `100 req / 2 min` 配额，统一写入各自大区分区 `.jsonl.zst` 分片并安全合并状态写入（单写线程或 SQLite 短事务锁）。

### 3. Silver ETL 增强（为 Phase 1 特征铺路）
- 在 `fact_arena_participants`（或新增 `fact_arena_participant_features`）补充正交标记与核心行为指标：
  - `non_trinket_item_count`（统计 `item0..5` 中非空且非纯兑换券装备数）
  - `has_shardblade`（`220012` 是否在 `item0..5` 中）
  - `build_mode`：`shardblade_confirmed`（含 `220012`）、`anvil_attempt`（不含 `220012` 但 `non_trinket_item_count <= 1` 且 `gold_spent >= 4000`）、`standard`（其余常规出装）
  - `ability_uses`（从 `challenges.abilityUses` 提取，用于衡量技能施放频率）
  - `effective_heal_shield`（从 `challenges.effectiveHealAndShielding` 提取，比原始护盾值更准确）
  - `team_dmg_share`、`team_tank_share`、`team_cc_share`、`team_heal_shield_share`（在 3 人小队内实时归一化，零存活时长偏差）
  - `has_role_bending_augment`（标记极端角色变形海克斯，默认可配置清单如 `ADAPt`、`EscAPADe`、`Draw Your Sword`、`Goliath`、`Tank Engine` 等）

---

## 三、Milestone 2：Phase 1–2 英雄定位重分类与对照验证（样本达到 ≥ 5,000 局后运行）

### 1. Phase 1：官方基线与单局软聚类（`src/lol_analysis/research/`）
- **特征构建器（`features.py`）**：按单局 `(match_id, participant_id)` 生成尺度不变行为矩阵（物理/魔法/真实伤害比、4 项队内占比、减伤抗性比、自我续航比、收割比、技能频次 + 静态射程与近/远程），并与常规出装属性画像（AP/AD/穿甲/攻速/暴击/坦克/辅助装权重）做正交关联。
- **软聚类与多态流派审计（`clustering.py`）**：
  - 使用 **GMM / NMF**（按 BIC / 轮廓系数与跨服稳定性选原型数 $K \approx 8\text{–}12$）拟合单局角色原型；
  - 计算每位英雄的**原型概率分布**、**香农流派熵**，以及 **KR / EUW1 / NA1 三服原型分布余弦相似度**；
  - 自动输出高熵摇摆英雄清单及 2–3 个主流派子画像（同时对比“全量对局” vs “剔除变形海克斯对局” vs “剔除锻体局”的稳定性差异）。
- **下游对照基线（`benchmark.py`）**：
  - 构造 3 人小队集合特征，交叉验证对比 **M0（单英雄加性）**、**M1（Legacy Class）**、**M2（New Subclass）** 与 **M2.5（纯数据软原型分布）** 对小队名次与 Top 3 胜率的预测表现，并识别跨局高频同队 PUUID 对做开黑敏感性检验。

### 2. Phase 2：精简 3×6 机制要素拆解与消融校验
- 从 Meraki / CDragon 技能描述半自动预标 **6–8 个客观 3×6 硬机制标签**（射程档位、强开硬控、多段/穿墙位移、百分比/真伤打肉、无敌/复活保命、阵地/召唤物控制、强团队回复护盾），输出 YAML 供你快速人工复核；
- 跑 **M3（官方+行为+机制要素）** 与 **M4（因子分解机 FM / 协同嵌入天花板）** 的消融对比，淘汰无信息量特征、保留真正解释 $\Delta_{\text{synergy}}$ 的核心要素。

---

## 四、执行节奏建议

确认本计划后，我将按以下顺序立即推进 **Milestone 1**：
1. 落地 `taxonomy` 三源同步模块 + `config/champion_overrides.yaml`，跑通 Patch `16.23` 全部 173 位英雄的 `dim_champion_taxonomy` 并展示校验结果（如 `805 Locke` / `904 Zaahen` 与高关注英雄预览）；
2. 升级 `ArenaCrawler` / `StateDB` / `ArenaETL`（纯 `16.23` 过滤、`queue_id` 精确匹配、分层种子、`crawl-multi` 三服并行、`build_mode` 锻体与队内占比特征）并通过全套单元测试；
3. 在本机启动首批 **`KR + EUW1 + NA1` 三服并行纯 `16.23`（Queue `1750`）** 持续采集任务（支持断点续传，先跑通验证速率与数据质量，再按你的目标量级挂机跑满 10,000–15,000 局）。
