# 🐑 羊毛雷达（woolradar）

自动监控 AI 限免、免费云资源、话费/银行立减金、购物神价、软件/游戏限免五类福利。

- **在线面板**：通过 GitHub Pages 自动发布（根目录 `index.html`）
- **自动更新**：GitHub Actions 每 30 分钟运行 `python3 wool.py routine`，抓源 → 去重 → 入库 → 推送 → 刷新面板并提交回本仓库
- **微信推送**：整点推送「限量/限时汇总」，每天北京时间 8:00 推送《今日羊毛日报》（走 WxPusher，密钥存于仓库 Actions Secrets 的 `WXPUSHER_JSON`）

## 本地手动运行

```bash
python3 wool.py check      # 抓一轮所有源，入库并刷新面板
python3 wool.py routine    # 定时入口（含整点汇总 / 日报推送）
python3 wool.py dashboard  # 重新生成 data/dashboard.html
python3 wool.py status     # 查看信息源状态
```
