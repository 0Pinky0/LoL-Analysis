# 腾讯云（TX 服务器）部署与 Riot Personal API Key 申请指引

目标公网地址：`https://z-foundry.com/lol-arena/`  
Riot 域名校验地址：`https://z-foundry.com/riot.txt`

---

## 一、腾讯云服务器一键部署（推荐 systemd + uv）

### 1. 拉取代码并同步依赖
```bash
git clone https://github.com/0Pinky0/LoL-Analysis.git /opt/lol-analysis
cd /opt/lol-analysis

# 如尚未安装 uv：
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"

# 安装依赖（国内服务器建议配清华源加速）
uv sync --default-index https://pypi.tuna.tsinghua.edu.cn/simple
```

### 2. 配置 API Key 与 `riot.txt`
```bash
# 方式 A：使用 .env（推荐）
cp .env.example .env
vim .env
# 填入：
# RIOT_API_KEY=RGAPI-你的密钥
# RIOT_TXT_CONTENT=从 Riot Developer Portal 复制的校验串

# 方式 B：或直接把校验串写入 /opt/lol-analysis/riot.txt，密钥写入 /opt/lol-analysis/api-key.txt
```

### 3. 初始化静态数据并抓取一批样本对局
> 建议至少先抓 30–100 局斗魂对局并生成 Silver Parquet，这样 Riot 审核员打开网页即可直接看到饱满的英雄/双人数据与可点击预览的真实战报，即便 Development Key 24h 后过期页面也依然完整可用。

```bash
uv run lol-arena sync-static --patch latest
uv run lol-arena crawl --platform kr --max-matches 50
# 如果本地电脑已经抓好了 data/ 目录，也可以直接 scp/rsync data/silver 和 data/static 到服务器
```

### 4. 配置 systemd 常驻服务
```bash
sudo cp deploy/lol-arena-web.service /etc/systemd/system/
# 注意：如你不是 root 用户，请把服务文件中的 WorkingDirectory 和 uv 路径改成实际用户路径
sudo systemctl daemon-reload
sudo systemctl enable --now lol-arena-web
sudo systemctl status lol-arena-web

# 本机验证：
curl http://127.0.0.1:8000/api/health
curl http://127.0.0.1:8000/riot.txt
```

### 5. 配置 Nginx 反代至 `z-foundry.com/lol-arena`
将 `deploy/nginx-z-foundry-lol-arena.conf` 中的三个 `location` 块复制到你现有的 `z-foundry.com` HTTPS `server { ... }` 配置段内，然后重载 Nginx：

```bash
sudo nginx -t
sudo systemctl reload nginx

# 公网验证：
curl -i https://z-foundry.com/riot.txt
curl -s https://z-foundry.com/lol-arena/api/health
```

---

## 二、Riot Developer Portal 申请 Personal API Key 填写参考

1. 登录 [Riot Developer Portal](https://developer.riotgames.com/) → **Register Product** → 选择 **Personal API Key**。
2. **Product Name**：`LoL Arena Review`
3. **Product URL**：`https://z-foundry.com/lol-arena/`
4. **Domain Verification (`riot.txt`)**：复制 Portal 提供的校验码，写入服务器 `/opt/lol-analysis/riot.txt`（或 `.env` 的 `RIOT_TXT_CONTENT`），确认 `https://z-foundry.com/riot.txt` 返回 `200 OK` 纯文本后再点击 Verify。
5. **Product Description（可直接参考以下英文模板填写）**：

```text
LoL Arena Review (https://z-foundry.com/lol-arena/) is a small personal web tool built for myself and a small group of friends to review our League of Legends Arena (Queue 1700 / CHERRY) match history and explore basic champion & duo statistics.

Core features:
1. Personal Arena Match Review: Look up a Riot ID (via ACCOUNT-V1 and MATCH-V5) to review recent Arena games, placements, damage/healing stats, and full 16-player post-game scoreboards (strictly historical post-game review; no in-game overlay or real-time decision assistance).
2. Champion & Duo Overview: Aggregate champion pick counts, ban rates, top-4 rates, and duo champion pairings across patches using static assets from Data Dragon and CommunityDragon.
3. Arena Codex: A searchable encyclopedia of Arena augments and items showing descriptions and rarity only.

Policy compliance:
- Strictly NO augment win rates, NO Arena item win rates, and NO augment/item average placement rankings are displayed anywhere on the site.
- Uses server-side caching (10-minute TTL) and dynamic header-based rate limiting to respect Riot API limits.
- Includes the official Riot Legal Jibber Jabber disclaimer in the site footer.
```
