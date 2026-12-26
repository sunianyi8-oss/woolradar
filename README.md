# 苏念一专属羊毛雷达 · Freebie Radar

自动巡检公开福利来源、去重入库、生成深色可视化面板，并把值得领的福利推送到微信。

- **在线面板**：https://mrsu.store/
- **英文名称**：Freebie Radar

## 数据来源

| 来源 | 内容 | 状态 |
| --- | --- | --- |
| Exskill（StackPrice API） | 免费 AI 模型额度、免费软件工具 | ✅ 公开 API |
| 线报酷 | 购物优惠、话费红包、限时福利 | ✅ 公开 API |
| 爱Q生活网 | 话费 / 银行立减金 / 活动线报 | ✅ 直连 |
| OpenRouter | 新增免费模型 | ✅ 官方 API |
| Free for Dev | 免费开发者资源（新增条目） | ✅ GitHub API |
| Epic | 每周免费游戏 | ✅ 官方 API |
| LINUX DO 福利区 | 软件限免 / 兑换码 / 免费服务器 | ⚠️ 受 Cloudflare / 网络限制，失败时跳过并记录 |

## 面板功能（`dashboard_template.html`）

- 今日新增福利、即将截止、热门推荐、分类福利（AI会员 / 免费游戏 / 软件限免 / 开发者福利 / 购物优惠 / 生活福利）
- 搜索、分类筛选、排序（综合推荐 / 最新入库 / 截止最近）
- 收藏（localStorage）、福利详情弹窗、截止倒计时、跳转官方入口
- 我的到期提醒：在详情里点「标记已领取」，记录自动续费 / 取消期限（保存在本机浏览器，距期限 24 小时内会在页面顶部提示）
- 所有数据来自实际抓取的公开源；无数据时显示空状态，不虚构价格或活动

## 自动巡检（GitHub Actions）

- 工作流：`.github/workflows/radar.yml`
- 定时：`cron: '*/10 * * * *'`（GitHub 调度可能延迟，外部定时器可手动触发 `workflow_dispatch`）
- 每次运行：抓取 → 去重入库 → 生成面板 → 提交回仓库 → GitHub Pages 发布
- 推送：登录后走 GitHub Secrets 中的 `WXPUSHER_JSON`，每天北京时间 **08:00 / 20:00** 两个窗口汇总，全天最多主动推荐 **5 条**；没有合适内容不发；限量/限时条目按小时即时提醒

## 本地运行

```bash
python3 wool.py check      # 抓一轮所有源，入库并刷新面板
python3 wool.py routine    # 定时入口（抓取 + 每日/整点推送 + 刷新面板）
python3 wool.py dashboard  # 重新生成 data/dashboard.html
python3 wool.py status     # 查看信息源状态
```
